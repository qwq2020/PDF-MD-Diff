#!/usr/bin/env python3
"""按 references/anchors.md 的约定，把 MinerU 的 merged_layout.json 整理成 Obsidian 书文件夹。

产出（<书文件夹> = --out）：
    00-可跳转目录.md            索引笔记（列出各章节及页码）
    01-xxx.md, 02-xxx.md …     按章节拆分的 Markdown（frontmatter pdf + 页码锚点）
    <书名>.pdf                  主用 PDF（有 OCR 文字层时是文字层版本，否则是原件）
    <书名>-原稿.pdf             有 OCR 文字层时：原始扫描件/底稿副本
    attachments/
      book.json                书的配对与归档信息（第 2 版）
      <笔记名>/image-001.jpg…   该篇笔记用到的图片（原扩展名，按出现顺序编号）

用法：
    uv run --with pymupdf python build_book.py --pdf <原件.pdf> --mineru <工作目录>/MinerU --out <书文件夹>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import pymupdf

import book_card as bc

PAGE_RE = re.compile(r"<!--pdf-page\.(\d+)-->")
PRINTED_RE = re.compile(r"<!--p\.([^>]+?)-->")
PART_TITLE_RE = re.compile(r"^第\s*[一二三四五六七八九十百千零〇两\d]+\s*部分")
PART_BARE_RE = re.compile(r"^第\s*[一二三四五六七八九十百千零〇两\d]+\s*部分$")
CHAPTER_TITLE_RE = re.compile(r"^第\s*[一二三四五六七八九十百千零〇两\d]+\s*[章篇卷]")
SUB_TITLE_RE = re.compile(r"^(?:第\s*[一二三四五六七八九十百千零〇两\d]+\s*[节條条]|[一二三四五六七八九十]+、|[（(][一二三四五六七八九十]+[）)]|\d+\.\d+)")
TOC_TITLE_RE = re.compile(r"^(目录|目錄|目 录|contents)$", re.IGNORECASE)
TOC_LINE_RE = re.compile(r"^(?P<title>.*)[.…⋯·]{2,}\s*\(?(?P<page>[0-9]{1,4}|[ivxlcdmIVXLCDM]{1,8})\)?\s*$")
TOC_LINE_PLAIN_RE = re.compile(r"^(?P<title>.+?)\s+\((?P<page>[0-9]{1,4}|[ivxlcdmIVXLCDM]{1,8})\)\s*$")
FRONT_TITLE_RE = re.compile(r"^(推荐序|推荐語|推荐语|致读者|致讀者|前言|序言|自序|译者序|譯者序|中译本序|中譯本序|导读|導讀|导言|導言|引言|后记|後記|跋|附录|附錄|索引|参考文献|參考文獻|致谢|致謝|序$)")
COPYRIGHT_RE = re.compile(r"版权所有|版權所有|图书在版编目|圖書在版編目|ISBN|版权合同|出版发行|出版發行|印刷厂|印刷廠|定价|定價|CIP")
COVER_TITLE_RE = re.compile(r"^(封面|封底|书名页|書名頁|扉页|扉頁)$")
INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
IMAGE_MD_RE = re.compile(r'(!\[[^\]]*\]\()([^)]+)(\))')
HTML_IMG_RE = re.compile(r'(<img\b[^>]*?\bsrc=["\'])([^"\']+)(["\'])', re.IGNORECASE)
NOTE_TITLE_RE = re.compile(r"^(?:注释|注|註釋|注釋|註解|注文)$")
NOTE_ENTRY_RE = re.compile(r"^\s*(?:\[\s*(\d+)\s*\]|〔\s*(\d+)\s*〕|【\s*(\d+)\s*】|（\s*(\d+)\s*）|\(\s*(\d+)\s*\))\s*")
BODY_MARKER_RE = re.compile(r"(?<![\s\d])(?:\[\s*(\d+)\s*\](?!:)|〔\s*(\d+)\s*〕|【\s*(\d+)\s*】|（\s*(\d+)\s*）|\(\s*(\d+)\s*\))")


def smart_concat(parts: list[str]) -> str:
    out = ""
    for part in parts:
        if not part:
            continue
        if out and re.search(r"[A-Za-z0-9,.;:!?)\]]$", out) and re.match(r"[A-Za-z0-9(\[]", part):
            out += " "
        out += part
    return out


def clean_text(text: str) -> str:
    text = (text or "").replace("\r", "").replace("\u00a0", " ")
    return re.sub(r"[ \t]+", " ", text).strip()


def md_heading_text(md: str) -> str:
    return re.sub(r"^#+\s*", "", (md or "").strip()).strip()


def normalize_heading_text(text: str) -> str:
    """把「第 3 章」「信息来源」合出来的标题统一成「第3章 信息来源」。"""
    text = clean_text(text)
    # 「第 3 章 信息来源」中间的空格统一
    text = re.sub(r"^第\s*([一二三四五六七八九十百千零〇两\d]+)\s*([章篇卷节條条])\s*", r"第\1\2 ", text)
    # 「第3章信息来源」补一个空格，便于阅读，也便于 00 目录显示
    text = re.sub(
        r"^(第\s*[一二三四五六七八九十百千零〇两\d]+\s*[章篇卷])(?=[^\s])",
        lambda m: re.sub(r"\s+", "", m.group(1)) + " ",
        text,
    )
    return clean_text(text)


def heading_key(text: str) -> str:
    normalized = normalize_heading_text(md_heading_text(text))
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", normalized).lower()


def is_part_title(text: str) -> bool:
    return bool(PART_TITLE_RE.match(md_heading_text(text)))


def normalize_part_text(text: str) -> str:
    text = clean_text(md_heading_text(text))
    text = re.sub(r"^(第\s*[一二三四五六七八九十百千零〇两\d]+\s*部分)\s*", r"\1 ", text)
    return clean_text(text)


def is_chapter_title(text: str) -> bool:
    return bool(CHAPTER_TITLE_RE.match(md_heading_text(text)))


def is_front_title(text: str) -> bool:
    return bool(FRONT_TITLE_RE.match(md_heading_text(text)))


def is_sub_title(text: str) -> bool:
    clean = md_heading_text(text)
    return bool(SUB_TITLE_RE.match(clean)) and not is_part_title(clean) and not is_front_title(clean)


def sanitize_filename(title: str) -> str:
    name = INVALID_FILENAME_RE.sub("", title or "").strip().strip(".")
    name = re.sub(r"\s+", "", name)
    return name[:40] or "未命名章节"


def collect_page_numbers(page: dict) -> str | None:
    """从 MinerU 的 discarded_blocks（有时是 para_blocks）里找 page_number 块。"""
    blocks = list(page.get("discarded_blocks", []) or []) + list(page.get("para_blocks", []) or [])
    for block in blocks:
        if block.get("type") != "page_number":
            continue
        text = "".join(
            (span.get("content") or "")
            for line in block.get("lines", [])
            for span in line.get("spans", [])
        )
        text = clean_text(text)
        if text:
            return text
    return None


def normalize_printed(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    if re.fullmatch(r"\d{1,4}", text):
        return text
    if re.fullmatch(r"[ivxlcdmIVXLCDM]{1,8}", text):
        return text
    if re.fullmatch(r"[一二三四五六七八九十百千零〇两]{1,6}", text):
        return text
    return None


def compute_printed(pages: list[dict]) -> tuple[int | None, dict[int, str], dict[int, str], list[tuple[int, str, int, str]]]:
    """返回 (printedPageOffset 众数, 实测页码, 推定页码, 页码跳变记录)。

    printedPageOffset 按约定取全书「物理页 − 印刷页」的众数；但整本书常插入
    未编页码的插页/图版，偏移会分段变化，所以缺失页的推定用左右最近实测页的
    偏移，而不是全书统一众数。
    """
    verified: dict[int, str] = {}
    for page in pages:
        phys = page.get("page_idx", 0) + 1
        value = normalize_printed(collect_page_numbers(page))
        if value is not None:
            verified[phys] = value

    diffs: Counter[int] = Counter()
    for phys, value in verified.items():
        if value.isdigit():
            diff = phys - int(value)
            if -500 < diff < 500:
                diffs[diff] += 1
    offset: int | None = None
    if diffs:
        offset = sorted(diffs.items(), key=lambda kv: (-kv[1], abs(kv[0])))[0][0]

    numeric = sorted((p, int(v)) for p, v in verified.items() if v.isdigit())

    def offset_at(phys: int) -> int | None:
        left = [(p, v) for p, v in numeric if p < phys]
        right = [(p, v) for p, v in numeric if p > phys]
        lo = (phys - left[-1][0], left[-1][0] - left[-1][1]) if left else None
        ro = (right[0][0] - phys, right[0][0] - right[0][1]) if right else None
        if lo and ro:
            if lo[1] == ro[1]:
                return lo[1]
            return lo[1] if lo[0] <= ro[0] else ro[1]
        if lo:
            return lo[1]
        if ro:
            return ro[1]
        return None

    estimated: dict[int, str] = {}
    page_count = len(pages)
    for phys in range(1, page_count + 1):
        if phys in verified:
            continue
        off = offset_at(phys)
        if off is None:
            continue
        guess = phys - off
        if 1 <= guess <= 5000:
            estimated[phys] = str(guess)

    jumps: list[tuple[int, str, int, str]] = []
    for (p1, v1), (p2, v2) in zip(numeric, numeric[1:]):
        if p2 == p1 + 1 and v2 != v1 + 1:
            jumps.append((p2, str(v1), v2, str(v2)))
    return offset, verified, estimated, jumps


def span_text(span: dict) -> str:
    if span.get("content"):
        return str(span["content"])
    if span.get("html"):
        return str(span["html"])
    if span.get("latex"):
        return str(span["latex"])
    return ""


def block_text(block: dict) -> str:
    parts: list[str] = []
    for line in block.get("lines", []) or []:
        line_parts = [span_text(span) for span in line.get("spans", []) or []]
        parts.append(smart_concat(line_parts))
    return smart_concat(parts)


def find_table_html(block: dict) -> str | None:
    for sub in block.get("blocks", []) or []:
        for line in sub.get("lines", []) or []:
            for span in line.get("spans", []) or []:
                if span.get("html"):
                    return str(span["html"])
    for line in block.get("lines", []) or []:
        for span in line.get("spans", []) or []:
            if span.get("html"):
                return str(span["html"])
    return None


def find_images(block: dict) -> list[str]:
    found: list[str] = []

    def walk(node: dict) -> None:
        for key in ("image_path", "img_path"):
            value = node.get(key)
            if value and isinstance(value, str) and value not in found:
                found.append(value)
        for sub in node.get("blocks", []) or []:
            walk(sub)
        for line in node.get("lines", []) or []:
            for span in line.get("spans", []) or []:
                if span.get("type") == "image":
                    walk(span)

    walk(block)
    return found


def page_text_lines(page: dict) -> list[str]:
    """按 MinerU 原始换行拆开一页里的文字行；目录页靠这个还原条目。"""
    lines: list[str] = []
    for block in page.get("para_blocks", []) or []:
        if (block.get("type") or "").lower() in ("header", "page_number", "footer"):
            continue
        for line in block.get("lines", []) or []:
            for span in line.get("spans", []) or []:
                raw = span_text(span).replace("\r", "")
                for piece in raw.split("\n"):
                    text = clean_text(piece)
                    if text:
                        lines.append(text)
    return lines


def page_title_texts(page: dict) -> list[str]:
    titles: list[str] = []
    for block in page.get("para_blocks", []) or []:
        if (block.get("type") or "").lower() != "title":
            continue
        text = block_text(block)
        if text:
            titles.append(text)
    return titles


def page_has_prose(page: dict) -> bool:
    for block in page.get("para_blocks", []) or []:
        if (block.get("type") or "").lower() not in ("text", "list"):
            continue
        if len(block_text(block)) >= 120:
            return True
    return False


def parse_toc_line(line: str) -> tuple[str, str] | None:
    match = TOC_LINE_RE.match(line) or TOC_LINE_PLAIN_RE.match(line)
    if not match:
        return None
    title = re.sub(r"\s+", " ", match.group("title")).strip()
    title = title.rstrip(".…⋯· ").strip()
    if not title:
        return None
    return title, match.group("page")


def looks_like_toc_page(page: dict, lines: list[str]) -> bool:
    if page_has_prose(page) and not any(parse_toc_line(line) for line in lines):
        return False
    candidates = [line for line in lines if line and not TOC_TITLE_RE.match(line)]
    if not candidates:
        return False
    numbered = 0
    entry_like = 0
    for line in candidates:
        if parse_toc_line(line):
            numbered += 1
            entry_like += 1
        elif is_part_title(line) or is_front_title(line) or is_sub_title(line):
            entry_like += 1
    if numbered == 0:
        return False
    return entry_like / len(candidates) >= 0.5


def detect_toc(pages: list[dict]) -> tuple[set[int], list[dict]]:
    """识别原书目录页，按原目录页的文字结构解析出「部分 / 章」条目。

    只认原目录页，不读 PDF 书签：书签可能缺失或错乱，原目录页才是书的真实结构。
    """
    ordered = sorted(pages, key=lambda p: p.get("page_idx", 0))
    toc_pages: set[int] = set()
    entries: list[dict] = []
    pending: dict | None = None
    started = False

    def flush() -> None:
        nonlocal pending
        if pending and pending.get("title"):
            entries.append(pending)
        pending = None

    def start_entry(kind: str, title: str, printed_page: str | None) -> None:
        nonlocal pending
        flush()
        pending = {
            "kind": kind,
            "title": title,
            "printed_page": printed_page,
            "level": 2 if (kind == "chapter" and is_sub_title(title)) else 1,
        }

    for page in ordered:
        phys = page.get("page_idx", 0) + 1
        lines = page_text_lines(page)
        has_toc_title = any(TOC_TITLE_RE.match(line) for line in lines) or any(
            TOC_TITLE_RE.match(title) for title in page_title_texts(page)
        )
        if not started:
            if not has_toc_title:
                continue
            started = True
            toc_pages.add(phys)
        else:
            if not looks_like_toc_page(page, lines):
                break
            toc_pages.add(phys)

        for raw in lines:
            line = clean_text(raw)
            if not line or TOC_TITLE_RE.match(line):
                continue
            parsed = parse_toc_line(line)
            if parsed:
                title, printed_page = parsed
                if pending and not pending.get("printed_page") and not (
                    is_part_title(title) or is_chapter_title(title) or is_front_title(title) or is_sub_title(title)
                ):
                    # 上一行是换行的标题前半段，这一行补上标题后半段
                    title = smart_concat([pending["title"], title])
                    kind = pending["kind"]
                else:
                    kind = "part" if is_part_title(title) else "chapter"
                start_entry(kind, title, printed_page)
                flush()
                continue
            if is_part_title(line):
                start_entry("part", line, None)
                continue
            if is_front_title(line) or is_sub_title(line):
                start_entry("chapter", line, None)
                continue
            # 没页码也不是新条目：当作上一条的换行续写
            if pending and not pending.get("printed_page"):
                pending["title"] = smart_concat([pending["title"], line])
    flush()
    return toc_pages, entries


def detect_skipped_pages(pages: list[dict], toc_pages: set[int], title: str) -> set[int]:
    """封面/书名页/版权页/原书目录页不进正文，记进 skippedPages。"""
    page_by_num = {p.get("page_idx", 0) + 1: p for p in pages}
    page_nums = sorted(page_by_num)
    if not page_nums:
        return set(toc_pages)
    skipped: set[int] = set(toc_pages)
    page_count = max(page_nums)

    # 卷首：正文开始前没有长段落、没有有效目录的页（封面、书名页、扉页、版权页）
    for phys in page_nums:
        if phys > min(6, page_count):
            break
        if phys in toc_pages:
            break
        page = page_by_num[phys]
        lines = page_text_lines(page)
        titles = page_title_texts(page)
        if any(COVER_TITLE_RE.match(t) for t in titles):
            skipped.add(phys)
            continue
        if page_has_prose(page):
            break
        if any(COPYRIGHT_RE.search(line) for line in lines) and sum(1 for line in lines if COPYRIGHT_RE.search(line)) >= 2:
            skipped.add(phys)
            continue
        # 封面、书名页通常只有书名、作者、出版社与图片，没有成段正文
        if len("".join(lines)) < 120:
            skipped.add(phys)
            continue
        break

    # 书末版权页
    for phys in page_nums[-5:]:
        page = page_by_num[phys]
        lines = page_text_lines(page)
        titles = page_title_texts(page)
        text = " ".join(lines)
        if any(COVER_TITLE_RE.match(t) for t in titles) or titles == ["版权"] or titles == ["版權"]:
            skipped.add(phys)
            continue
        if sum(1 for _ in COPYRIGHT_RE.finditer(text)) >= 2 and not page_has_prose(page):
            skipped.add(phys)
            continue
        if sum(1 for _ in COPYRIGHT_RE.finditer(text)) >= 3:
            skipped.add(phys)
    return skipped


def compact_ranges(numbers: set[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for number in sorted(numbers):
        if out and number == out[-1][1] + 1:
            out[-1][1] = number
        else:
            out.append([number, number])
    return out


class Builder:
    def __init__(self, pages: list[dict], page_count: int, offset: int | None, verified: dict[int, str], estimated: dict[int, str]):
        self.pages = pages
        self.page_count = page_count
        self.offset = offset
        self.verified = verified
        self.estimated = estimated
        self.anchors_emitted: set[int] = set()
        self.continuation_pages: list[int] = []

    def printed_for(self, phys: int) -> str | None:
        return self.verified.get(phys) or self.estimated.get(phys)

    def page_anchor(self, phys: int) -> str:
        physical, printed = self.split_page_anchor(phys)
        return physical + (printed or "")

    def split_page_anchor(self, phys: int) -> tuple[str, str | None]:
        physical = f"<!--pdf-page.{phys}-->"
        printed = self.printed_for(phys)
        return physical, (f"<!--p.{printed}-->" if printed else None)

    def render_block(self, block: dict, phys: int) -> dict | None:
        """把一个 para_block 渲染成 {kind, md, spans_next}。跨页锚点内嵌到 md 里。"""
        btype = (block.get("type") or "text").lower()
        lines = block.get("lines", []) or []
        pieces: list[dict] = []  # {"text": str, "span": dict}

        def cross_anchor_for(span: dict) -> str:
            if not span.get("cross_page"):
                return ""
            nxt = phys + 1
            if nxt > self.page_count or nxt in self.anchors_emitted:
                return ""
            self.anchors_emitted.add(nxt)
            self.continuation_pages.append(nxt)
            return self.page_anchor(nxt)

        if btype == "table":
            html = find_table_html(block)
            if html:
                return {"kind": "table", "md": html.strip(), "spans_next": False}
            images = find_images(block)
            if images:
                md = "\n\n".join(f"![表格]({path})" for path in images)
                return {"kind": "table", "md": md, "spans_next": False}
            return None

        if btype == "image":
            images = find_images(block)
            if not images:
                return None
            return {"kind": "image", "md": "\n\n".join(f"![]({path})" for path in images), "spans_next": False}

        if btype in ("equation", "interline_equation"):
            latex = ""
            for line in lines:
                for span in line.get("spans", []) or []:
                    latex += span.get("content") or span.get("latex") or ""
            if not latex.strip():
                return None
            return {"kind": "equation", "md": f"$$\n{latex.strip()}\n$$", "spans_next": False}

        # text / title / list / 其他：按行拼接 span
        rendered_lines: list[str] = []
        spans_next = False
        for line in lines:
            line_parts: list[str] = []
            for span in line.get("spans", []) or []:
                anchor = cross_anchor_for(span)
                if anchor:
                    spans_next = True
                    line_parts.append(anchor)
                text = span_text(span)
                if text:
                    line_parts.append(text.replace("\n", ""))
            rendered_lines.append(smart_concat(line_parts))
        md = smart_concat([ln for ln in rendered_lines if ln]).strip()
        if not md:
            return None
        if btype == "title":
            level = block.get("level") or block.get("text_level") or 1
            try:
                level = min(max(int(level), 1), 6)
            except Exception:
                level = 1
            return {"kind": "heading", "level": level, "md": "#" * level + " " + md, "spans_next": spans_next}
        if btype == "list":
            md = "\n".join(f"- {ln}" for ln in rendered_lines if ln)
            return {"kind": "para", "md": md, "spans_next": spans_next}
        return {"kind": "para", "md": md, "spans_next": spans_next}

    def build_items(self) -> list[dict]:
        items: list[dict] = []
        for page in sorted(self.pages, key=lambda p: p.get("page_idx", 0)):
            phys = page.get("page_idx", 0) + 1
            rendered: list[dict] = []
            for block in page.get("para_blocks", []) or []:
                if (block.get("type") or "").lower() in ("header", "page_number", "footer"):
                    continue
                result = self.render_block(block, phys)
                if result:
                    rendered.append(result)
            if phys not in self.anchors_emitted:
                if rendered and rendered[0].get("kind") == "heading":
                    # 页首就是标题：物理页锚点独占一段放在标题前；印刷页锚点与标题分开，留在标题后
                    physical, printed = self.split_page_anchor(phys)
                    items.append({"start_page": phys, "end_page": phys, "kind": "anchor", "md": physical})
                    self.anchors_emitted.add(phys)
                    for r_index, result in enumerate(rendered):
                        items.append({
                            "start_page": phys,
                            "end_page": phys + 1 if result.get("spans_next") else phys,
                            "kind": result.get("kind", "para"),
                            "level": result.get("level"),
                            "md": result["md"],
                        })
                        if r_index == 0 and printed:
                            items.append({"start_page": phys, "end_page": phys, "kind": "anchor", "md": printed})
                    continue
                items.append({"start_page": phys, "end_page": phys, "kind": "anchor", "md": self.page_anchor(phys)})
                self.anchors_emitted.add(phys)
            for result in rendered:
                items.append({
                    "start_page": phys,
                    "end_page": phys + 1 if result.get("spans_next") else phys,
                    "kind": result.get("kind", "para"),
                    "level": result.get("level"),
                    "md": result["md"],
                })
        return items


def preprocess_part_items(items: list[dict]) -> list[dict]:
    """把「第X部分」标成非标题的分组块；拆成两行的部分标题也先合起来。"""
    out: list[dict] = []
    skip: set[int] = set()
    for i, raw in enumerate(items):
        if i in skip:
            continue
        item = dict(raw)
        if item["kind"] == "heading":
            text = md_heading_text(item["md"])
            if is_part_title(text):
                if PART_BARE_RE.match(text):
                    j = i + 1
                    while j < len(items) and items[j]["kind"] == "anchor":
                        j += 1
                    if j < len(items) and items[j]["kind"] == "heading":
                        nxt = md_heading_text(items[j]["md"])
                        if not is_part_title(nxt):
                            text = f"{text} {nxt}"
                            skip.add(j)
                item["kind"] = "part"
                item["md"] = f"**{normalize_part_text(text)}**"
                item.pop("level", None)
        out.append(item)
    return out


def normalize_chapter_items(items: list[dict], canonical_title: str | None = None) -> list[dict]:
    """章开头连续的标题块合并成一个一级标题；其余标题最多到二级，部分标题只加粗。"""
    out = preprocess_part_items(items)
    merged: list[dict] = []
    idx = 0
    while idx < len(out):
        item = out[idx]
        if item["kind"] == "para":
            text = clean_text(item["md"])
            if is_part_title(text):
                item["kind"] = "part"
                item["md"] = f"**{normalize_part_text(text)}**"
                if PART_BARE_RE.match(text):
                    j = idx + 1
                    if j < len(out) and out[j]["kind"] == "para" and out[j]["start_page"] == item["start_page"]:
                        nxt = clean_text(out[j]["md"])
                        if len(nxt) <= 40 and not is_chapter_title(nxt):
                            item["md"] = f"**{normalize_part_text(f'{text} {nxt}')}**"
                            idx += 1
        merged.append(item)
        idx += 1
    out = merged
    k = 0
    while k < len(out) and out[k]["kind"] in ("anchor", "part"):
        k += 1
    heading_idxs: list[int] = []
    canonical_key = heading_key(canonical_title or "")
    j = k
    while j < len(out):
        item = out[j]
        if item["kind"] == "anchor":
            j += 1
            continue
        if item["kind"] == "heading":
            heading_idxs.append(j)
            j += 1
            continue
        if item["kind"] == "para":
            text = clean_text(item["md"])
            key = heading_key(text)
            if len(text) <= 40 and (
                CHAPTER_TITLE_RE.match(text)
                or (canonical_key and key and (key in canonical_key or canonical_key in key))
            ):
                heading_idxs.append(j)
                j += 1
                continue
        break
    chapter_heading: dict | None = None
    if heading_idxs:
        first_idx = heading_idxs[0]
        title = normalize_heading_text(canonical_title or " ".join(md_heading_text(out[i]["md"]) for i in heading_idxs))
        chapter_heading = out[first_idx]
        chapter_heading["kind"] = "heading"
        chapter_heading["level"] = 1
        chapter_heading["md"] = f"# {title}"
        for idx in reversed(heading_idxs[1:]):
            del out[idx]
    elif canonical_title:
        insert_at = k if k < len(out) else len(out)
        start_page = out[insert_at]["start_page"] if insert_at < len(out) else (out[-1]["start_page"] if out else 1)
        chapter_heading = {
            "start_page": start_page,
            "end_page": start_page,
            "kind": "heading",
            "level": 1,
            "md": f"# {normalize_heading_text(canonical_title)}",
        }
        out.insert(insert_at, chapter_heading)
    if chapter_heading:
        chapter_heading["kind"] = "heading"
        chapter_heading["level"] = 1
        chapter_heading["md"] = f"# {md_heading_text(chapter_heading['md'])}"
    chapter_title_key = heading_key(md_heading_text(chapter_heading["md"])) if chapter_heading else ""
    num_match = re.match(r"^第\s*[一二三四五六七八九十百千零〇两\d]+\s*章", md_heading_text(chapter_heading["md"])) if chapter_heading else None
    chapter_prefix_key = heading_key(num_match.group(0)) if num_match else ""
    running_pages: set[int] = set()
    if chapter_prefix_key:
        for item in out:
            if item is chapter_heading or item["kind"] != "heading":
                continue
            if heading_key(md_heading_text(item["md"])) == chapter_prefix_key:
                running_pages.add(int(item.get("start_page") or 1))
    cleaned: list[dict] = []
    for item in out:
        if item is chapter_heading:
            cleaned.append(item)
            continue
        if item["kind"] == "heading":
            text = md_heading_text(item["md"])
            key = heading_key(text)
            page = int(item.get("start_page") or 1)
            if key == chapter_title_key or page in running_pages:
                continue
            if is_part_title(text):
                item["kind"] = "part"
                item["md"] = f"**{normalize_part_text(text)}**"
                item.pop("level", None)
                cleaned.append(item)
                continue
            text = normalize_heading_text(text)
            try:
                level = int(item.get("level") or 2)
            except Exception:
                level = 2
            level = max(2, min(level, 6))
            item["level"] = level
            item["md"] = "#" * level + " " + text
        elif item["kind"] == "part":
            text = normalize_part_text(md_heading_text(item["md"]).strip("*").strip())
            item["md"] = f"**{text}**"
        cleaned.append(item)
    return cleaned


def marker_number(match: re.Match[str]) -> int:
    return int(next(g for g in match.groups() if g is not None))


def is_note_title_item(item: dict) -> bool:
    if item.get("kind") not in ("heading", "para"):
        return False
    text = md_heading_text(item["md"]) if item["kind"] == "heading" else clean_text(item["md"])
    return bool(NOTE_TITLE_RE.match(text.strip()))


def convert_chapter_footnotes(items: list[dict]) -> tuple[list[dict], dict]:
    """按 anchors.md 第三节把一章的脚注改成 Markdown 脚注：正文 [^n]，文末 --- 后 [^n]: 定义。

    注意区由「注释/注」标题或文末连续编号的注文块识别；定义移到章末分隔线后，
    去掉注释标题；定义开头不写锚点，跨页接缝锚点/独立锚点保留在注文里的原位置。
    """
    stats: dict = {"notes": 0, "warnings": []}
    heading_idx = None
    for i, it in enumerate(items):
        if is_note_title_item(it):
            if any(x.get("kind") == "para" and NOTE_ENTRY_RE.match(x.get("md", "")) for x in items[i + 1:]):
                heading_idx = i
    if heading_idx is not None:
        body_items = items[:heading_idx]
        note_region = items[heading_idx + 1:]
    else:
        j = len(items) - 1
        nums: list[int] = []
        start_idx = None
        while j >= 0:
            it = items[j]
            if it.get("kind") == "anchor":
                j -= 1
                continue
            if it.get("kind") == "para":
                m = NOTE_ENTRY_RE.match(it["md"])
                if m:
                    nums.append(marker_number(m))
                    start_idx = j
                    j -= 1
                    continue
            break
        if start_idx is None:
            return items, stats
        nums.reverse()
        if not (nums and nums[0] == 1 and nums == list(range(1, len(nums) + 1))):
            return items, stats
        body_items = items[:start_idx]
        note_region = items[start_idx:]

    notes: list[dict] = []
    region_out: list[tuple[str, dict | int]] = []
    pending_anchors: list[dict] = []
    for it in note_region:
        kind = it.get("kind")
        if kind == "anchor":
            pending_anchors.append(it)
            continue
        if kind not in ("para", "heading"):
            stats["warnings"].append(f"注释区里有暂不支持自动转换的块（{kind}），未自动转换")
            return items, {"notes": 0, "warnings": stats["warnings"]}
        md = md_heading_text(it["md"]) if kind == "heading" else it["md"]
        m = NOTE_ENTRY_RE.match(md)
        if m:
            for anchor in pending_anchors:
                region_out.append(("anchor", anchor))
            pending_anchors = []
            content = md[m.end():].strip()
            notes.append({
                "old": marker_number(m),
                "paras": [content] if content else [""],
                "start_page": it["start_page"],
                "end_page": it.get("end_page", it["start_page"]),
            })
            region_out.append(("note", len(notes) - 1))
            continue
        if not notes:
            stats["warnings"].append("注释区里第一条就不是带编号的注文，未自动转换")
            return items, {"notes": 0, "warnings": stats["warnings"]}
        anchored = "".join(a["md"] for a in pending_anchors)
        pending_anchors = []
        text = md.strip()
        notes[-1]["paras"].append((anchored + text) if anchored else text)
        notes[-1]["end_page"] = max(notes[-1]["end_page"], it.get("start_page", notes[-1]["end_page"]))
    for anchor in pending_anchors:
        region_out.append(("anchor", anchor))
    if not notes:
        return items, stats

    old_nums = [n["old"] for n in notes]
    count = len(notes)
    mapping: dict[int, int] | None
    if old_nums == list(range(1, count + 1)):
        mapping = {n: n for n in old_nums}
        mode = "preserve"
    elif len(set(old_nums)) == count:
        mapping = {old: new for new, old in enumerate(old_nums, start=1)}
        mode = "renumber"
    else:
        mapping = None
        mode = "order"

    if mapping is not None:
        found: set[int] = set()
        allowed = set(mapping)

        def replace_known(match: re.Match[str]) -> str:
            num = marker_number(match)
            if num in allowed:
                found.add(num)
                return f"[^{mapping[num]}]"
            return match.group(0)

        for it in body_items:
            if it.get("kind") in ("para", "heading"):
                it["md"] = BODY_MARKER_RE.sub(replace_known, it["md"])
        missing = sorted(allowed - found)
        if missing:
            stats["warnings"].append(f"注释编号 {missing} 在正文里没找到对应注号，未替换引用")
        new_nums = [mapping[old] for old in old_nums]
    else:
        occurrences = 0
        allowed = set(old_nums)
        for it in body_items:
            if it.get("kind") in ("para", "heading"):
                occurrences += sum(1 for m in BODY_MARKER_RE.finditer(it["md"]) if marker_number(m) in allowed)
        if occurrences != count:
            stats["warnings"].append(
                f"注释原编号有重复且正文注号匹配数（{occurrences}）与注释条数（{count}）不一致，未自动转换"
            )
            return items, {"notes": 0, "warnings": stats["warnings"]}
        counter = [0]

        def replace_in_order(match: re.Match[str]) -> str:
            num = marker_number(match)
            if num in allowed:
                counter[0] += 1
                return f"[^{counter[0]}]"
            return match.group(0)

        for it in body_items:
            if it.get("kind") in ("para", "heading"):
                it["md"] = BODY_MARKER_RE.sub(replace_in_order, it["md"])
        new_nums = list(range(1, count + 1))

    new_items = list(body_items)
    hr_page = notes[0]["start_page"]
    new_items.append({"start_page": hr_page, "end_page": hr_page, "kind": "hr", "md": "---"})
    for tag, value in region_out:
        if tag == "anchor":
            new_items.append(dict(value))  # type: ignore[arg-type]
            continue
        note = notes[int(value)]
        parts: list[str] = []
        for para in note["paras"]:
            lines = para.split("\n")
            lines[0] = lines[0].strip()
            block = "\n".join([lines[0]] + [("    " + ln) if ln.strip() else "" for ln in lines[1:]])
            parts.append(block)
        text = parts[0] + "".join("\n\n    " + p for p in parts[1:])
        num = new_nums[int(value)]
        new_items.append({
            "start_page": note["start_page"],
            "end_page": note["end_page"],
            "kind": "para",
            "md": f"[^{num}]: {text}".rstrip(),
        })
    stats["notes"] = count
    stats["mode"] = mode
    return new_items, stats


def collect_headings(items: list[dict]) -> list[dict]:
    out: list[dict] = []
    for item in items:
        if item["kind"] != "heading":
            continue
        out.append({
            "text": md_heading_text(item["md"]),
            "level": int(item.get("level") or 1),
            "page": int(item.get("start_page") or 1),
        })
    return out


def split_from_headings(items: list[dict], page_count: int) -> list[dict]:
    candidates = []
    for index, item in enumerate(items):
        if item["kind"] != "heading":
            continue
        text = md_heading_text(item["md"])
        if is_part_title(text):
            continue
        if is_chapter_title(text) or is_front_title(text) or int(item.get("level") or 1) <= 1:
            candidates.append(index)
    splits: list[dict] = []
    seen: set[int] = set()
    for index in candidates:
        start = int(items[index]["start_page"])
        if start in seen:
            continue
        seen.add(start)
        # 同一页开头的连续标题块合成一个标题（如「第3章」+「信息来源」）
        parts = []
        j = index
        while j < len(items):
            if items[j]["kind"] == "anchor":
                j += 1
                continue
            if items[j]["kind"] == "heading":
                parts.append(md_heading_text(items[j]["md"]))
                j += 1
                continue
            break
        title = normalize_heading_text(" ".join(parts)) or f"第{start}页"
        splits.append({"start": start, "title": title})
    return splits


def build_printed_candidates(builder: "Builder", page_count: int) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for phys in range(1, page_count + 1):
        value = builder.printed_for(phys)
        if value:
            out.setdefault(str(value), []).append(phys)
    return out


def resolve_toc_layout(
    toc_entries: list[dict],
    builder: "Builder",
    page_count: int,
    items: list[dict],
    skipped_pages: set[int],
    pages_by_num: dict[int, dict],
    first_content_page: int | None,
) -> tuple[list[dict], list[str]]:
    """按原书目录页解析出的顺序建立「部分 → 章」结构，并把章对应到物理页。"""
    warnings: list[str] = []
    printed_candidates = build_printed_candidates(builder, page_count)
    headings = []
    page_heading_keys: dict[int, list[str]] = {}
    for item in items:
        if item["kind"] == "heading":
            text = md_heading_text(item["md"])
            page = int(item["start_page"])
            headings.append({"key": heading_key(text), "page": page, "text": text})
            page_heading_keys.setdefault(page, []).append(heading_key(text))
        elif item["kind"] == "part":
            headings.append({"key": heading_key(md_heading_text(item["md"])), "page": int(item["start_page"]), "text": md_heading_text(item["md"]), "part": True})

    def page_is_title(page: int, title: str) -> bool:
        key = heading_key(title)
        keys = page_heading_keys.get(page, [])
        if key and key in keys:
            return True
        prefix_match = CHAPTER_TITLE_RE.match(title)
        if prefix_match and key:
            pre_key = heading_key(prefix_match.group(0))
            rem_key = key[len(pre_key):] if key.startswith(pre_key) else ""
            if pre_key and rem_key:
                lines = page_text_lines(pages_by_num.get(page, {}))
                has_prefix = any(len(line) <= 24 and heading_key(line) == pre_key for line in lines)
                if has_prefix and any(k and (k == rem_key or k in rem_key or rem_key in k) for k in keys):
                    return True
        return any(k and len(k) <= len(key) + 10 and key in k for k in keys)

    def find_title_pages(title: str, min_page: int) -> list[int]:
        return sorted({h["page"] for h in headings if not h.get("part") and h["page"] >= min_page and page_is_title(h["page"], title)})

    def match_heading(title: str, prev_start: int) -> int | None:
        pages = find_title_pages(title, prev_start)
        return min(pages) if pages else None

    groups: list[dict] = []
    current: dict | None = None
    prev_start = 1
    for entry in toc_entries:
        if entry["kind"] == "part":
            current = {"part": clean_text(entry["title"]), "chapters": []}
            groups.append(current)
            continue
        if entry.get("level", 1) == 2:
            # 目录里列出的二级条目留在正文里做小标题，不单独拆文件
            continue
        if current is None:
            current = {"part": None, "chapters": []}
            groups.append(current)
        title = normalize_heading_text(entry["title"])
        start: int | None = None
        printed_page = entry.get("printed_page")
        if printed_page:
            candidates = printed_candidates.get(str(printed_page), [])
            candidates = [p for p in candidates if p >= prev_start] or candidates
            strong = [p for p in candidates if page_is_title(p, title)]
            if strong:
                start = min(strong)
            elif candidates:
                start = min(candidates)
        if start is None:
            start = match_heading(title, prev_start)
        if start is None:
            warnings.append(f"目录条目「{title}」找不到对应正文页，已跳过")
            continue
        if start < prev_start:
            # 同一页不能开始新的一章；用正文标题再找一次
            retry = match_heading(title, prev_start)
            if retry is not None:
                start = retry
        if start < 1 or start > page_count:
            warnings.append(f"目录条目「{title}」页码越界，已跳过")
            continue
        current["chapters"].append({
            "start": start,
            "title": title,
            "toc_title": title,
            "headings": [],
        })
        prev_start = max(prev_start, start)

    # 目录没列、但在目录第一条之前的正文（如中译本序），按正文标题补一个章节
    if groups and first_content_page:
        first_chapter = next((ch for g in groups for ch in g["chapters"]), None)
        if first_chapter and first_content_page < first_chapter["start"] and first_content_page not in skipped_pages:
            page = pages_by_num.get(first_content_page)
            lines = page_text_lines(page) if page else []
            leading_title = None
            for keyword in ("中译本序", "中譯本序", "译者序", "譯者序", "推荐序", "推荐語", "推荐语", "前言", "序言", "导言", "導言", "导读", "導讀", "致读者", "致讀者"):
                if any(keyword in line and len(line) <= 40 for line in lines[:10]):
                    leading_title = keyword
                    break
            if not leading_title:
                titles = page_title_texts(page) if page else []
                leading_title = normalize_heading_text(titles[0]) if titles else f"第{first_content_page}页"
            leading = {"start": first_content_page, "title": leading_title, "toc_title": leading_title, "headings": []}
            if groups and groups[0].get("part") is None:
                groups[0]["chapters"].insert(0, leading)
            else:
                groups.insert(0, {"part": None, "chapters": [leading]})

    # 部分扉页（只印「第X部分 …」的整页）并入下一章，避免落在上一章末尾
    prev_chapter_start = 0
    for group in groups:
        part_title = group.get("part")
        chapters = group["chapters"]
        if part_title and chapters:
            first = chapters[0]
            part_key = heading_key(part_title)
            for phys in range(prev_chapter_start + 1, first["start"]):
                if phys in skipped_pages or phys not in pages_by_num:
                    continue
                page = pages_by_num[phys]
                lines = page_text_lines(page)
                if not lines or len("".join(lines)) > 80:
                    continue
                line_key = heading_key(" ".join(lines))
                if part_key and (part_key in line_key or (line_key and line_key in part_key)):
                    first["start"] = min(first["start"], phys)
                    break
        for ch in chapters:
            prev_chapter_start = max(prev_chapter_start, ch["start"])

    groups = [g for g in groups if g["chapters"]]
    if not groups:
        return [], warnings
    # 按起始页排序，保持部分内的顺序
    for group in groups:
        group["chapters"].sort(key=lambda c: c["start"])
    groups.sort(key=lambda g: min(ch["start"] for ch in g["chapters"]))
    return groups, warnings


def unique_names(splits: list[dict]) -> list[dict]:
    used: set[str] = set()
    for index, split in enumerate(splits, start=1):
        base = sanitize_filename(split["title"])
        name = f"{index:02d}-{base}"
        suffix = 2
        while name in used:
            name = f"{index:02d}-{base}-{suffix}"
            suffix += 1
        used.add(name)
        split["file"] = name + ".md"
    return splits


def parse_anchor_pages(text: str) -> list[int]:
    return [int(m.group(1)) for m in PAGE_RE.finditer(text)]


def parse_printed_pages(text: str) -> list[str]:
    return [m.group(1) for m in PRINTED_RE.finditer(text)]


def same_path(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return a.resolve() == b.resolve()


def derive_title(pdf: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    stem = pdf.stem
    if stem.endswith("-原稿"):
        return stem[: -len("-原稿")]
    return stem


def find_text_layer(explicit: str | None) -> Path | None:
    if not explicit:
        return None
    candidate = Path(explicit).resolve()
    if candidate.exists():
        return candidate
    print(f"提示：指定的文字层 PDF 不存在，按没有文字层处理：{candidate}", file=sys.stderr)
    return None


def place_pdfs(pdf: Path, out: Path, title: str, text_layer_src: Path | None) -> tuple[Path, Path | None, str, str]:
    """按新目录约定放置 PDF：主用 <书名>.pdf，有 OCR 文字层时原件另存 <书名>-原稿.pdf。"""
    main_pdf = out / f"{title}.pdf"
    original_pdf = out / f"{title}-原稿.pdf"
    if text_layer_src:
        # 先保留原件，再放文字层版本（即使源原件恰好就在 main_pdf 位置上也不会丢）
        if not same_path(pdf, original_pdf):
            shutil.copy2(pdf, original_pdf)
        if not same_path(text_layer_src, main_pdf):
            shutil.copy2(text_layer_src, main_pdf)
        return main_pdf, original_pdf, main_pdf.name, original_pdf.name
    if not same_path(pdf, main_pdf):
        shutil.copy2(pdf, main_pdf)
    return main_pdf, None, main_pdf.name, main_pdf.name


def rewrite_chapter_images(body_md: str, chapter_stem: str, src_images: Path, attachments_dir: Path) -> tuple[str, int, list[str]]:
    """把本章引用的图片复制到 attachments/<笔记名>/image-001.ext，并把正文链接改成相对路径。"""
    target_dir = attachments_dir / chapter_stem
    if target_dir.exists():
        shutil.rmtree(target_dir)
    mapping: dict[str, str] = {}
    missing: list[str] = []

    def replace_ref(ref: str) -> str:
        cleaned = ref.strip().strip("<>")
        if cleaned.startswith(("http://", "https://", "data:", "obsidian://")):
            return ref
        if cleaned in mapping:
            return mapping[cleaned]
        name = Path(cleaned.replace("\\", "/")).name
        source = src_images / name
        if not source.is_file():
            if cleaned not in missing:
                missing.append(cleaned)
            return ref
        target_dir.mkdir(parents=True, exist_ok=True)
        extension = source.suffix or Path(name).suffix or ".jpg"
        index = len(mapping) + 1
        while (target_dir / f"image-{index:03d}{extension}").exists():
            index += 1
        new_name = f"image-{index:03d}{extension}"
        shutil.copy2(source, target_dir / new_name)
        new_ref = f"attachments/{chapter_stem}/{new_name}"
        mapping[cleaned] = new_ref
        return new_ref

    def replace_md(match: re.Match[str]) -> str:
        return f"{match.group(1)}{replace_ref(match.group(2))}{match.group(3)}"

    updated = IMAGE_MD_RE.sub(replace_md, body_md)
    updated = HTML_IMG_RE.sub(lambda m: f"{m.group(1)}{replace_ref(m.group(2))}{m.group(3)}", updated)
    return updated, len(mapping), missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按 anchors.md 把 MinerU 结果整理成书文件夹")
    parser.add_argument("--pdf", required=True, help="原件 PDF 路径")
    parser.add_argument("--mineru", required=True, help="MinerU 产物目录（含 merged_layout.json）")
    parser.add_argument("--out", required=True, help="输出书文件夹")
    parser.add_argument("--text-layer-pdf", help="OCR 文字层 PDF 路径（需要时显式指定）")
    parser.add_argument("--title", help="书名（默认取 PDF 文件名，自动去掉 -原稿 后缀）")
    parser.add_argument("--split", choices=["auto", "toc", "titles", "single"], default="auto", help="拆章依据（默认 auto：优先原书目录页，没有目录页再用正文标题）")
    parser.add_argument("--report", help="过程报告写到哪（默认写到书文件夹旁边的 <书名>-转换报告.md）")
    parser.add_argument("--template", help="书籍卡模板路径（默认读 .env.local 的 PDF_BOOK2MD_TEMPLATE）")
    parser.add_argument("--metadata-json", help="补充元数据 JSON（author/publisher/published_date/edition/summary/tags/summaries）")
    parser.add_argument("--vault", help="用于扫描已有 doc_id 的知识库根目录（默认读 PDF_BOOK2MD_VAULT）")
    parser.add_argument("--doc-id-start", help="从指定编号开始分配 doc_id，例如 book-0043（默认自动取库内最大编号 +1）")
    args = parser.parse_args(argv)

    try:
        template_path, template_fields = bc.load_template(args.template)
        metadata_overrides = bc.load_metadata_json(args.metadata_json)
    except bc.BookCardError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    pdf = Path(args.pdf).resolve()
    out = Path(args.out).resolve()
    mineru = Path(args.mineru).resolve()
    layout_path = mineru / "merged_layout.json"
    if not pdf.exists():
        print(f"找不到 PDF：{pdf}", file=sys.stderr)
        return 2
    if not layout_path.exists():
        print(f"找不到 {layout_path}，请先运行 mineru_convert.py", file=sys.stderr)
        return 2

    layout = json.loads(layout_path.read_text(encoding="utf-8"))
    pages = sorted(layout.get("pdf_info", []), key=lambda p: p.get("page_idx", 0))
    doc = pymupdf.open(str(pdf))
    page_count = doc.page_count
    doc.close()
    title = derive_title(pdf, args.title)

    out.mkdir(parents=True, exist_ok=True)
    attachments_dir = out / "attachments"
    attachments_dir.mkdir(exist_ok=True)
    src_images = mineru / "images"

    vault = bc.resolve_vault_path(args.vault)
    if not vault and not args.doc_id_start:
        print(
            "无法分配 doc_id：未配置 PDF_BOOK2MD_VAULT，也未传入 --vault 或 --doc-id-start。\n"
            f"请在 {bc.REPO_ROOT / '.env.local'} 中配置知识库根目录后重试；本次转换已停止。",
            file=sys.stderr,
        )
        return 2
    vocab = bc.load_tag_vocab(vault)
    book_meta, meta_sources, meta_warnings = bc.collect_book_metadata(
        pdf, out, title, metadata_overrides, vocab
    )
    for warning in meta_warnings:
        print(f"提示：{warning}", file=sys.stderr)
    summaries = metadata_overrides.get("summaries")
    if not isinstance(summaries, dict):
        summaries = {}

    scan_roots = [root for root in (vault, out) if root]
    existing_ids = bc.collect_doc_ids(scan_roots)
    used_ids = set(existing_ids)
    if args.doc_id_start:
        next_num = bc.parse_doc_id_start(args.doc_id_start)
    else:
        nums = [int(m.group(1)) for item in used_ids if (m := re.match(r"^book-(\d+)$", item))]
        next_num = max(nums, default=0) + 1
    assigned_ids: set[str] = set()

    def allocate_doc_id(path: Path) -> str:
        nonlocal next_num
        if path.exists():
            old = bc.read_frontmatter(path).get("doc_id")
            if isinstance(old, str) and re.match(r"^book-\d+$", old) and old not in assigned_ids:
                assigned_ids.add(old)
                used_ids.add(old)
                return old
        while True:
            candidate = bc.next_doc_id("book", next_num)
            next_num += 1
            if candidate not in used_ids and candidate not in assigned_ids:
                assigned_ids.add(candidate)
                used_ids.add(candidate)
                return candidate

    def existing_or_new(path: Path, field: str, default: str) -> str:
        if path.exists():
            old = bc.read_frontmatter(path).get(field)
            if isinstance(old, str) and old.strip():
                return old
        return default

    def file_values(path: Path, summary: str) -> dict:
        return {
            "title": title,
            "pdf": f"[[{pdf_ref_name}]]",
            "doc_id": allocate_doc_id(path),
            "doc_type": "book",
            "author": book_meta.get("author", ""),
            "publisher": book_meta.get("publisher", ""),
            "published_date": book_meta.get("published_date", ""),
            "edition": book_meta.get("edition", ""),
            "created": existing_or_new(path, "created", now),
            "updated": existing_or_new(path, "updated", now),
            "summary": summary,
            "tags": book_meta.get("tags", []),
        }

    now = bc.format_timestamp()

    # PDF：主用 <书名>.pdf；有 OCR 文字层时原件另存 <书名>-原稿.pdf
    text_layer_src = find_text_layer(args.text_layer_pdf)
    _, _, pdf_ref_name, original_pdf_name = place_pdfs(pdf, out, title, text_layer_src)

    # 印刷页码与偏移
    offset, verified, estimated, mismatch = compute_printed(pages)
    builder = Builder(pages, page_count, offset, verified, estimated)
    items = builder.build_items()
    pages_by_num = {p.get("page_idx", 0) + 1: p for p in pages}

    # 原书目录页只作为生成 00-可跳转目录.md 的依据，不转成正文；封面、版权页同样跳过
    toc_pages, toc_entries = detect_toc(pages)
    skipped_pages = detect_skipped_pages(pages, toc_pages, title)
    first_content_page = next(
        (
            phys
            for phys in sorted(pages_by_num)
            if phys not in skipped_pages and page_text_lines(pages_by_num[phys])
        ),
        None,
    )

    # 拆章
    split_mode = args.split
    split_source = "single"
    groups: list[dict] = []
    split_warnings: list[str] = []
    if split_mode in ("auto", "toc"):
        groups, split_warnings = resolve_toc_layout(
            toc_entries, builder, page_count, items, skipped_pages, pages_by_num, first_content_page
        )
        if groups:
            split_source = "toc"
    if not groups and split_mode in ("auto", "titles"):
        raw_splits = split_from_headings(items, page_count)
        if raw_splits:
            groups = [{
                "part": None,
                "chapters": [
                    {"start": s["start"], "title": s["title"], "toc_title": s["title"], "headings": []}
                    for s in raw_splits
                ],
            }]
            split_source = "titles"
    if not groups:
        groups = [{
            "part": None,
            "chapters": [{"start": 1, "title": title, "toc_title": title, "headings": []}],
        }]
        split_source = "single"

    # 去掉重复起始页，保证每章至少有一个文件
    seen_starts: set[int] = set()
    chapters: list[dict] = []
    for group in groups:
        kept = []
        for chapter in group["chapters"]:
            if chapter["start"] in seen_starts:
                continue
            seen_starts.add(chapter["start"])
            kept.append(chapter)
            chapters.append(chapter)
        group["chapters"] = kept
    groups = [g for g in groups if g["chapters"]]
    unique_names(chapters)

    # 分文件
    chapter_files: list[dict] = []
    total_images = 0
    total_footnotes = 0
    footnote_warnings: list[str] = []
    missing_images: list[str] = []
    for index, chapter in enumerate(chapters):
        start = chapter["start"]
        end_exclusive = chapters[index + 1]["start"] if index + 1 < len(chapters) else page_count + 1
        file_items = [
            it for it in items
            if start <= it["start_page"] < end_exclusive and it["start_page"] not in skipped_pages
        ]
        if not file_items:
            chapter["path"] = None
            split_warnings.append(f"章节「{chapter['title']}」起始页 {start} 没有可输出的内容，已跳过")
            continue
        file_items = normalize_chapter_items(file_items, chapter.get("toc_title") or chapter["title"])
        file_items, fn_stats = convert_chapter_footnotes(file_items)
        total_footnotes += int(fn_stats.get("notes", 0))
        for warning in fn_stats.get("warnings", []):
            footnote_warnings.append(f"{chapter['file']}：{warning}")
        chapter["headings"] = collect_headings(file_items)
        if chapter["headings"]:
            chapter["title"] = chapter["headings"][0]["text"]
        body_md = "\n\n".join(it["md"] for it in file_items).strip()
        if index > 0 and start not in skipped_pages:
            prev_text = "\n\n".join(part["body"] for part in chapter_files)
            already = f"<!--pdf-page.{start}-->" in prev_text
            if already:
                # 上一文件已有这一页的锚点（跨页段落）：本文件开头写续页锚点
                body_md = builder.page_anchor(start) + "\n\n" + body_md
            elif not PAGE_RE.search(body_md) or int(PAGE_RE.search(body_md).group(1)) != start:
                body_md = builder.page_anchor(start) + "\n\n" + body_md
        chapter_stem = chapter["file"][:-3]
        body_md, used_images, missing = rewrite_chapter_images(body_md, chapter_stem, src_images, attachments_dir)
        total_images += used_images
        for item in missing:
            if item not in missing_images:
                missing_images.append(item)
        path = out / chapter["file"]
        summary = existing_or_new(path, "summary", "")
        if not summary:
            summary = str(
                summaries.get(chapter["file"])
                or summaries.get(chapter["title"])
                or ""
            ).strip()
        if not summary:
            summary = bc.extractive_summary(body_md)
        if not summary:
            summary = f"《{title}》章节：{chapter['title']}。"
        full_md = bc.render_book_markdown(
            template_fields,
            file_values(path, summary),
            "\n" + body_md + "\n",
            title,
            now,
        )
        path.write_text(full_md, encoding="utf-8")
        anchor_pages = parse_anchor_pages(body_md)
        printed_pages = parse_printed_pages(body_md)
        chapter["path"] = chapter["file"]
        chapter["start"] = min(anchor_pages) if anchor_pages else start
        chapter["end"] = max(anchor_pages) if anchor_pages else end_exclusive - 1
        chapter["printed"] = printed_pages
        chapter["body"] = body_md
        chapter_files.append(chapter)

    # 可跳转目录：以原书目录页结构为基准（部分只加粗，不使用 Markdown 标题），补充正文小标题
    index_lines = [f"# {title} · 可跳转目录", ""]
    for group in groups:
        if group.get("part"):
            if index_lines and index_lines[-1] != "":
                index_lines.append("")
            index_lines.append(f"**{group['part']}**")
            index_lines.append("")
        for chapter in group["chapters"]:
            if not chapter.get("path"):
                continue
            printed = ""
            if chapter.get("printed"):
                printed = f" · 印刷页 p.{chapter['printed'][0]}" + (
                    f"–{chapter['printed'][-1]}" if len(chapter["printed"]) > 1 else ""
                )
            pages_label = (
                f"PDF 第 {chapter['start']} 页"
                if chapter["start"] == chapter["end"]
                else f"PDF 第 {chapter['start']}–{chapter['end']} 页"
            )
            link_name = chapter["path"][:-3]
            index_lines.append(f"- [[{link_name}|{chapter['title']}]] — {pages_label}{printed}")
            chapter_key = heading_key(chapter["title"])
            num_match = re.match(r"^第\s*[一二三四五六七八九十百千零〇两\d]+\s*章", chapter["title"])
            chapter_prefix_key = heading_key(num_match.group(0)) if num_match else ""
            running_pages = {
                h["page"] for h in chapter.get("headings", [])
                if chapter_prefix_key and heading_key(h["text"]) == chapter_prefix_key
            }
            seen_subkeys: set[str] = set()
            for heading in chapter.get("headings", []):
                if heading["level"] not in (2, 3):
                    continue
                if heading["page"] in running_pages:
                    continue
                sub_key = heading_key(heading["text"])
                if sub_key == chapter_key or sub_key in seen_subkeys:
                    continue
                if heading_key(chapter["title"]).endswith(sub_key) and heading["page"] == chapter["start"]:
                    continue
                seen_subkeys.add(sub_key)
                link_heading = heading["text"].replace("|", "｜").replace("#", "＃").replace("[", "［").replace("]", "］")
                sub_label = f"PDF 第 {heading['page']} 页"
                printed_sub = builder.printed_for(heading["page"])
                if printed_sub:
                    sub_label += f" · 印刷页 p.{printed_sub}"
                index_lines.append(f"  - [[{link_name}#{link_heading}|{link_heading}]] — {sub_label}")
    index_lines.append("")
    index_path = out / "00-可跳转目录.md"
    index_summary = existing_or_new(index_path, "summary", "")
    if not index_summary:
        index_summary = str(summaries.get(index_path.name, "") or "").strip()
    if not index_summary:
        index_summary = f"《{title}》可跳转目录，按原书结构列出章节、PDF 页码与印刷页码。"
    index_md = bc.render_book_markdown(
        template_fields,
        file_values(index_path, index_summary),
        "\n" + "\n".join(index_lines),
        title,
        now,
    )
    index_path.write_text(index_md, encoding="utf-8")

    # book.json
    files_json = []
    for chapter in chapter_files:
        entry = {"path": chapter["path"], "pdfPages": [chapter["start"], chapter["end"]]}
        if chapter.get("printed"):
            entry["printedPages"] = (
                chapter["printed"][0]
                if chapter["printed"][0] == chapter["printed"][-1]
                else f"{chapter['printed'][0]}-{chapter['printed'][-1]}"
            )
        files_json.append(entry)
    book_id = "lunzhu2md-" + hashlib.sha1(f"{title}:{page_count}".encode("utf-8")).hexdigest()[:10]
    book_json = {
        "version": 2,
        "id": book_id,
        "title": title,
        "pdf": pdf_ref_name,
        "originalPdf": original_pdf_name,
        "pageCount": page_count,
        "printedPageOffset": offset,
        "writingMode": "horizontal-tb",
        "indexNote": "00-可跳转目录.md",
        "files": files_json,
        "generator": "pdf-book2md 0.2.0",
    }
    skipped_ranges = compact_ranges(skipped_pages)
    if skipped_ranges:
        book_json["skippedPages"] = skipped_ranges
    book_json_path = attachments_dir / "book.json"
    book_json_path.write_text(json.dumps(book_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 过程报告：默认写到书文件夹旁边的 <书名>-转换报告.md，不放进成品书文件夹
    report_path = Path(args.report).resolve() if args.report else (out.parent / f"{title}-转换报告.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    covered = sorted({p for c in chapter_files for p in parse_anchor_pages(c["body"])})
    covered_set = set(covered)
    required_pages = [p for p in range(1, page_count + 1) if p not in skipped_pages]
    missing_pages = [p for p in required_pages if p not in covered_set]
    estimated_pages = sorted(estimated.keys())
    report = [
        f"# 转换报告 · {title}",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 输入 PDF：{pdf.name}（{page_count} 页）",
        f"- 主用 PDF：{pdf_ref_name}" + ("（OCR 文字层版本）" if text_layer_src else "（原件，无 OCR 副本）"),
        f"- 原始底稿：{original_pdf_name}" + ("" if text_layer_src else "（与主用同一份）"),
        f"- 拆章依据：{ {'toc': '原书目录页', 'titles': '正文标题', 'single': '整本一个文件'}[split_source] }，共 {len(chapter_files)} 个章节文件",
        f"- 页码偏移 printedPageOffset：{offset if offset is not None else '未能推定'}（物理页 = 印刷页 + 偏移）",
        f"- 实测到印刷页码的页：{len(verified)} 页；按偏移推定的页：{len(estimated_pages)} 页；没有印刷页锚点的页：{page_count - len(verified) - len(estimated_pages)} 页",
        f"- 跨页接缝锚点（插在段中）：{len(builder.continuation_pages)} 处；涉及页：{sorted(set(builder.continuation_pages)) if builder.continuation_pages else '无'}",
        f"- 不转成正文的页（skippedPages）：{skipped_ranges if skipped_ranges else '无'}",
        f"- 正文锚点覆盖：{len(covered_set & set(required_pages))}/{len(required_pages)} 页" + ("（全覆盖）" if not missing_pages else f"，缺：{missing_pages[:50]}"),
        f"- 图片：已复制 {total_images} 张到 attachments/<笔记名>/，每篇笔记内按 image-001… 编号" + (f"；缺失 {len(missing_images)} 张：{missing_images[:20]}" if missing_images else ""),
        f"- 脚注：按 Markdown 脚注写法整理 {total_footnotes} 条（正文 `[^n]`，定义集中在文末 `---` 之后，不写注释标题）" + (f"；提示：{'；'.join(footnote_warnings[:20])}" if footnote_warnings else ""),
        f"- 书的配对信息：attachments/book.json",
        f"- 书籍卡模板：{template_path}",
        f"- 元数据来源：{'；'.join(meta_sources) if meta_sources else '未找到同目录同名 Markdown，也未读到 PDF 元数据'}",
    ]
    for warning in meta_warnings:
        report.append(f"- **待补元数据**：{warning}")
    for warning in split_warnings:
        report.append(f"- 提示：{warning}")
    if estimated_pages:
        report.append(f"- **待核（推定印刷页）**：未读到明确页码、已按邻近实测页偏移补齐的 {len(estimated_pages)} 页：" + "、".join(str(p) for p in estimated_pages) + "。请抽查。")
    if mismatch:
        report.append(f"- **待核（页码跳号）**：" + "；".join(f"PDF 第 {p2} 页：印刷页由 p.{v1} 跳到 p.{v2}" for p2, v1, v2val, v2 in mismatch) + "。多为书中插入未编页码的插页/图版，已照原页实测页码写锚点。")
    if builder.continuation_pages:
        report.append(f"- 跨页段落接缝所在物理页（锚点插在上一页段落末尾）：{sorted(set(builder.continuation_pages))}")
    report.append(f"- 空白页（正文块为空的页）：{sorted(p.get('page_idx', 0) + 1 for p in pages if not p.get('para_blocks')) or '无'}")
    report.append("")
    report_path.write_text("\n".join(report), encoding="utf-8")

    print(f"完成：{out}")
    print(f"  章节文件 {len(chapter_files)} 个；book.json id={book_id}；printedPageOffset={offset}")
    print(f"  PDF：{pdf_ref_name} / 原稿 {original_pdf_name}；图片 {total_images} 张；报告 {report_path}")
    print(f"  跳过页 {len(skipped_pages)} 页；锚点覆盖 {len(covered_set & set(required_pages))}/{len(required_pages)} 页" + ("" if not missing_pages else f"，缺页 {missing_pages[:20]}"))
    if missing_pages or missing_images:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())