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

PAGE_RE = re.compile(r"<!--pdf-page\.(\d+)-->")
PRINTED_RE = re.compile(r"<!--p\.([^>]+?)-->")
PART_TITLE_RE = re.compile(r"^第[一二三四五六七八九十百零〇两\d]+部分")
INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
IMAGE_MD_RE = re.compile(r'(!\[[^\]]*\]\()([^)]+)(\))')
HTML_IMG_RE = re.compile(r'(<img\b[^>]*?\bsrc=["\'])([^"\']+)(["\'])', re.IGNORECASE)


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


def split_from_outline(pdf: Path, page_count: int) -> list[dict]:
    doc = pymupdf.open(str(pdf))
    toc = doc.get_toc(simple=True) or []
    doc.close()
    entries: list[dict] = []
    pending_start: int | None = None
    seen_pages: set[int] = set()
    for level, raw_title, page in toc:
        title = re.sub(r"\s+", " ", (raw_title or "").replace("\r", " ").replace("\n", " ")).strip()
        if not title or not isinstance(page, int) or page < 1 or page > page_count:
            continue
        if PART_TITLE_RE.match(title):
            pending_start = page if pending_start is None else min(pending_start, page)
            continue
        start = min(page, pending_start) if pending_start else page
        pending_start = None
        if start in seen_pages:
            continue
        seen_pages.add(start)
        if title in ("目录", "目錄", "目 录"):
            title = "原书目录"
        entries.append({"start": start, "title": title})
    entries.sort(key=lambda e: e["start"])
    if not entries:
        return []
    splits: list[dict] = []
    if entries[0]["start"] > 1:
        splits.append({"start": 1, "title": "卷首"})
    splits.extend(entries)
    return splits


def split_from_headings(items: list[dict], page_count: int) -> list[dict]:
    splits = []
    seen: set[int] = set()
    for item in items:
        if item["kind"] == "heading" and item.get("level", 1) <= 1 and item["start_page"] not in seen:
            seen.add(item["start_page"])
            title = re.sub(r"^#+\s*", "", item["md"]).strip()
            splits.append({"start": item["start_page"], "title": title or f"第{item['start_page']}页"})
    if not splits:
        return []
    if splits[0]["start"] > 1:
        splits.insert(0, {"start": 1, "title": "卷首"})
    return splits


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
    parser.add_argument("--split", choices=["auto", "outline", "titles", "single"], default="auto", help="拆章依据（默认 auto：有书签用书签，否则用一级标题）")
    parser.add_argument("--report", help="过程报告写到哪（默认写到书文件夹旁边的 <书名>-转换报告.md）")
    args = parser.parse_args(argv)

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

    # PDF：主用 <书名>.pdf；有 OCR 文字层时原件另存 <书名>-原稿.pdf
    text_layer_src = find_text_layer(args.text_layer_pdf)
    _, _, pdf_ref_name, original_pdf_name = place_pdfs(pdf, out, title, text_layer_src)

    # 印刷页码与偏移
    offset, verified, estimated, mismatch = compute_printed(pages)
    builder = Builder(pages, page_count, offset, verified, estimated)
    items = builder.build_items()

    # 拆章
    split_mode = args.split
    splits: list[dict] = []
    split_source = "single"
    if split_mode in ("auto", "outline"):
        splits = split_from_outline(pdf, page_count)
        if splits:
            split_source = "outline"
    if not splits and split_mode in ("auto", "titles"):
        splits = split_from_headings(items, page_count)
        if splits:
            split_source = "titles"
    if not splits:
        splits = [{"start": 1, "title": title}]
        split_source = "single"
    splits = unique_names(splits)

    # 分文件
    chapter_files: list[dict] = []
    total_images = 0
    missing_images: list[str] = []
    for index, split in enumerate(splits):
        start = split["start"]
        end_exclusive = splits[index + 1]["start"] if index + 1 < len(splits) else page_count + 1
        if index == 0:
            file_items = [it for it in items if it["start_page"] < end_exclusive]
        else:
            file_items = [it for it in items if start <= it["start_page"] < end_exclusive]
        body_md = "\n\n".join(it["md"] for it in file_items).strip()
        if index > 0:
            prev_text = "\n\n".join(part["body"] for part in chapter_files)
            already = f"<!--pdf-page.{start}-->" in prev_text
            if already:
                # 上一文件已有这一页的锚点（跨页段落）：本文件开头写续页锚点
                body_md = builder.page_anchor(start) + "\n\n" + body_md
            elif not PAGE_RE.search(body_md) or int(PAGE_RE.search(body_md).group(1)) != start:
                body_md = builder.page_anchor(start) + "\n\n" + body_md
        chapter_stem = split["file"][:-3]
        body_md, used_images, missing = rewrite_chapter_images(body_md, chapter_stem, src_images, attachments_dir)
        total_images += used_images
        for item in missing:
            if item not in missing_images:
                missing_images.append(item)
        frontmatter = f'---\npdf: "[[{pdf_ref_name}]]"\n---\n\n'
        full_md = frontmatter + body_md + "\n"
        path = out / split["file"]
        path.write_text(full_md, encoding="utf-8")
        anchor_pages = parse_anchor_pages(body_md)
        printed_pages = parse_printed_pages(body_md)
        chapter_files.append({
            "path": split["file"],
            "title": split["title"],
            "start": min(anchor_pages) if anchor_pages else start,
            "end": max(anchor_pages) if anchor_pages else end_exclusive - 1,
            "printed": printed_pages,
            "body": body_md,
        })

    # 可跳转目录
    index_lines = [f"# {title} · 可跳转目录", ""]
    for chapter in chapter_files:
        printed = ""
        if chapter["printed"]:
            printed = f" · 印刷页 p.{chapter['printed'][0]}" + (f"–{chapter['printed'][-1]}" if len(chapter["printed"]) > 1 else "")
        pages_label = f"PDF 第 {chapter['start']} 页" if chapter["start"] == chapter["end"] else f"PDF 第 {chapter['start']}–{chapter['end']} 页"
        link_name = chapter["path"][:-3]
        index_lines.append(f"- [[{link_name}|{chapter['title']}]] — {pages_label}{printed}")
    index_lines.append("")
    index_frontmatter = f'---\npdf: "[[{pdf_ref_name}]]"\n---\n\n'
    (out / "00-可跳转目录.md").write_text(index_frontmatter + "\n".join(index_lines), encoding="utf-8")

    # book.json
    files_json = []
    for chapter in chapter_files:
        entry = {"path": chapter["path"], "pdfPages": [chapter["start"], chapter["end"]]}
        if chapter["printed"]:
            entry["printedPages"] = chapter["printed"][0] if chapter["printed"][0] == chapter["printed"][-1] else f"{chapter['printed'][0]}-{chapter['printed'][-1]}"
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
    book_json_path = attachments_dir / "book.json"
    book_json_path.write_text(json.dumps(book_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 过程报告：默认写到书文件夹旁边的 <书名>-转换报告.md，不放进成品书文件夹
    report_path = Path(args.report).resolve() if args.report else (out.parent / f"{title}-转换报告.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    covered = sorted({p for c in chapter_files for p in parse_anchor_pages(c["body"])})
    missing_pages = [p for p in range(1, page_count + 1) if p not in covered]
    estimated_pages = sorted(estimated.keys())
    report = [
        f"# 转换报告 · {title}",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 输入 PDF：{pdf.name}（{page_count} 页）",
        f"- 主用 PDF：{pdf_ref_name}" + ("（OCR 文字层版本）" if text_layer_src else "（原件，无 OCR 副本）"),
        f"- 原始底稿：{original_pdf_name}" + ("" if text_layer_src else "（与主用同一份）"),
        f"- 拆章依据：{ {'outline': 'PDF 书签目录', 'titles': 'MinerU 一级标题', 'single': '整本一个文件'}[split_source] }，共 {len(chapter_files)} 个章节文件",
        f"- 页码偏移 printedPageOffset：{offset if offset is not None else '未能推定'}（物理页 = 印刷页 + 偏移）",
        f"- 实测到印刷页码的页：{len(verified)} 页；按偏移推定的页：{len(estimated_pages)} 页；没有印刷页锚点的页：{page_count - len(verified) - len(estimated_pages)} 页",
        f"- 跨页接缝锚点（插在段中）：{len(builder.continuation_pages)} 处；涉及页：{sorted(set(builder.continuation_pages)) if builder.continuation_pages else '无'}",
        f"- 正文锚点覆盖：{len(covered)}/{page_count} 页" + ("（全覆盖）" if not missing_pages else f"，缺：{missing_pages[:50]}"),
        f"- 图片：已复制 {total_images} 张到 attachments/<笔记名>/，每篇笔记内按 image-001… 编号" + (f"；缺失 {len(missing_images)} 张：{missing_images[:20]}" if missing_images else ""),
        f"- 书的配对信息：attachments/book.json",
    ]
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
    print(f"  锚点覆盖 {len(covered)}/{page_count} 页" + ("" if not missing_pages else f"，缺页 {missing_pages[:20]}"))
    if missing_pages or missing_images:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())