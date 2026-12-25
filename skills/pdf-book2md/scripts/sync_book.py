#!/usr/bin/env python3
"""检查并修复书文件夹里的 attachments/book.json。

适用场景：手动修改、增删、重命名章节 Markdown 或删掉部分页面后，
book.json 里的 files / pdfPages / printedPages / pageCount / skippedPages
还停留在旧状态，导致 Obsidian 插件 PDF-MD Diff 不能正常显示目录或跳页。

脚本只依据书文件夹里的实际内容重新推导 book.json，不改动 Markdown、
PDF 和 00-可跳转目录.md；book.json 里已有的 conventions 等扩展字段会保留。

用法：
    uv run --with pymupdf python sync_book.py <书文件夹> [<书文件夹2> ...]          # 只检查，不写文件
    uv run --with pymupdf python sync_book.py <书文件夹> --fix                       # 检查并写入 book.json

没有 pymupdf 也能运行（只是 pageCount 回退为现有值或最大锚点页）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
PAGE_RE = re.compile(r"<!--pdf-page\.(\d+)-->")
PRINTED_RE = re.compile(r"<!--p\.([^>]+?)-->")
ANCHOR_RE = re.compile(r"<!--pdf-page\.(\d+)-->|<!--p\.([^>]+?)-->")
PDF_FIELD_RE = re.compile(r"^pdf\s*:\s*[\"']?\[\[(.+?)\]\][\"']?\s*$", re.M)
WIKI_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
CHAPTER_NAME_RE = re.compile(r"^\d+-.*\.md$")


def body_after_frontmatter(text: str) -> str:
    match = FRONTMATTER_RE.match(text)
    return text[match.end():] if match else text


def normalize_printed(raw: str | None) -> str | None:
    if not raw:
        return None
    value = raw.strip()
    if not value:
        return None
    if re.fullmatch(r"\d{1,4}", value):
        return value
    if re.fullmatch(r"[ivxlcdmIVXLCDM]{1,8}", value):
        return value.lower()
    if re.fullmatch(r"[一二三四五六七八九十百千零〇两]{1,6}", value):
        return value
    return None


def compact_ranges(pages: set[int] | list[int]) -> list[list[int]]:
    values = sorted(set(p for p in pages if isinstance(p, int) and p > 0))
    if not values:
        return []
    ranges: list[list[int]] = []
    start = prev = values[0]
    for page in values[1:]:
        if page == prev + 1:
            prev = page
            continue
        ranges.append([start, prev])
        start = prev = page
    ranges.append([start, prev])
    return ranges


def expand_ranges(raw, errors: list[str], label: str) -> set[int]:
    result: set[int] = set()
    if raw is None:
        return result
    if not isinstance(raw, list):
        errors.append(f"{label} 应为 [[起始页, 结束页], ...] 数组")
        return result
    for item in raw:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not all(isinstance(v, int) for v in item)
        ):
            errors.append(f"{label} 条目格式不对：{item!r}")
            continue
        start, end = item
        if start < 1 or end < start:
            errors.append(f"{label} 范围倒序或越界：{item!r}")
            continue
        result.update(range(start, end + 1))
    return result


def pdf_page_count(pdf_path: Path) -> tuple[int | None, str | None]:
    try:
        import pymupdf  # type: ignore
    except Exception as exc:
        return None, f"未安装 pymupdf，无法读取 PDF 页数（{exc}）"
    try:
        doc = pymupdf.open(str(pdf_path))
        try:
            return int(doc.page_count), None
        finally:
            doc.close()
    except Exception as exc:
        return None, f"读取 PDF 页数失败：{exc}"


def parse_markdown(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    body = body_after_frontmatter(text)
    pages = [int(m.group(1)) for m in PAGE_RE.finditer(body)]
    printed = [p for p in (normalize_printed(m.group(1)) for m in PRINTED_RE.finditer(body)) if p]

    pairs: list[tuple[int, str]] = []
    current_page: int | None = None
    for match in ANCHOR_RE.finditer(body):
        if match.group(1) is not None:
            current_page = int(match.group(1))
        elif current_page is not None:
            token = normalize_printed(match.group(2))
            if token:
                pairs.append((current_page, token))
    return {"text": text, "body": body, "pages": pages, "printed": printed, "pairs": pairs}


def compose_book(root: Path, existing: dict | None, errors: list[str], warnings: list[str]) -> tuple[dict, list[dict]]:
    """根据书文件夹现状组装一份新的 book.json；errors 是阻塞性问题。"""
    old = existing or {}
    title = str(old.get("title") or root.name).strip() or root.name
    attachments = root / "attachments"
    book_json_path = attachments / "book.json"

    pdfs = sorted(p.name for p in root.glob("*.pdf") if p.is_file())
    pdf_name = ""
    old_pdf = str(old.get("pdf") or "").strip()
    if old_pdf and (root / old_pdf).is_file():
        pdf_name = old_pdf
    else:
        main_candidates = [p for p in pdfs if not p.endswith("-原稿.pdf")]
        if len(main_candidates) == 1:
            pdf_name = main_candidates[0]
        elif main_candidates:
            pdf_name = main_candidates[0]
            warnings.append(f"书文件夹里有多个非原稿 PDF，暂用 {pdf_name}；其余：{main_candidates[1:]}")
        elif pdfs:
            pdf_name = pdfs[0]
    if not pdf_name:
        errors.append("书文件夹里找不到 PDF，无法确定 book.json 的 pdf 字段")

    original_name = str(old.get("originalPdf") or "").strip()
    if not original_name or not (root / original_name).is_file():
        stem = Path(pdf_name).stem if pdf_name else title
        candidate = f"{stem}-原稿.pdf"
        if (root / candidate).is_file():
            original_name = candidate
        elif pdf_name:
            original_name = pdf_name
        else:
            original_name = ""

    max_anchor_page = 0
    page_count = 0
    page_count_source = ""
    if pdf_name and (root / pdf_name).is_file():
        count, warning = pdf_page_count(root / pdf_name)
        if count is not None:
            page_count = count
            page_count_source = "PDF"
        elif warning:
            warnings.append(warning)
    if not page_count:
        old_count = old.get("pageCount")
        if isinstance(old_count, int) and old_count > 0:
            page_count = old_count
            page_count_source = "book.json 旧值"
        else:
            page_count_source = "最大锚点页"

    index_note = str(old.get("indexNote") or "").strip()
    if not index_note:
        if (root / "00-可跳转目录.md").is_file():
            index_note = "00-可跳转目录.md"
        elif old.get("indexNote"):
            index_note = str(old.get("indexNote"))
    if index_note and not (root / index_note).is_file():
        warnings.append(f"indexNote 指向的文件不存在：{index_note}")
    elif not index_note:
        warnings.append("没有 indexNote（00-可跳转目录.md 不存在）")

    entries: list[dict] = []
    covered_pages: set[int] = set()
    printed_pairs_all: list[tuple[int, str]] = []
    no_anchor_candidates: list[str] = []
    for path in sorted(root.glob("*.md"), key=lambda p: p.name):
        if path.name == index_note:
            continue
        parsed = parse_markdown(path)
        pages = parsed["pages"]
        if not pages:
            # 书籍元数据笔记（如 证券分析.md）没有页码锚点，不算章节文件；
            # 但形如 01-xxx.md 的章节如果完全没有锚点，提示一下。
            if CHAPTER_NAME_RE.match(path.name):
                no_anchor_candidates.append(path.name)
            continue
        printed = parsed["printed"]
        entry: dict = {"path": path.name, "pdfPages": [min(pages), max(pages)]}
        if printed:
            entry["printedPages"] = printed[0] if printed[0] == printed[-1] else f"{printed[0]}-{printed[-1]}"
        entries.append(entry)
        covered_pages.update(pages)
        printed_pairs_all.extend(parsed["pairs"])
        max_anchor_page = max(max_anchor_page, max(pages))

    if no_anchor_candidates:
        warnings.append("这些章节样式文件没有任何页码锚点，未列入 files：" + "、".join(no_anchor_candidates))

    if not page_count:
        page_count = max_anchor_page
        if page_count:
            warnings.append(f"未读到 PDF 总页数，pageCount 暂按最大锚点页 {page_count}；建议用 uv run --with pymupdf 运行以读取 PDF 实际页数")
        else:
            errors.append("无法确定 pageCount：PDF 页数读不到，Markdown 里也没有页码锚点")

    entries.sort(key=lambda e: (e["pdfPages"][0], e["path"]))
    prev_end = 0
    seen_files: dict[int, str] = {}
    for entry in entries:
        start, end = entry["pdfPages"]
        rel = entry["path"]
        if start < 1 or end < start:
            errors.append(f"{rel}: pdfPages 范围非法：{entry['pdfPages']}")
        if page_count and end > page_count:
            errors.append(f"{rel}: 末页 {end} 超出 PDF 总页数 {page_count}")
        if start < prev_end:
            errors.append(f"{rel}: 起始页 {start} 小于上一文件末页 {prev_end}（文件范围重叠）")
        elif start == prev_end:
            warnings.append(f"{rel}: 起始页与上一文件末页同为 {start}（续页锚点，允许）")
        prev_end = max(prev_end, end)

        parsed = parse_markdown(root / rel)
        pages = parsed["pages"]
        first = pages[0]
        seen: set[int] = set()
        for idx, page in enumerate(pages):
            if page in seen and not (idx == 1 and first == page):
                warnings.append(f"{rel}: 物理页 {page} 在同一个文件里重复出现")
            seen.add(page)
            if page in seen_files and seen_files[page] != rel and not (idx == 0 and page == max(0, start)):
                # 跨文件重复只在续页锚点位置提示，不重复算错误
                pass
            seen_files.setdefault(page, rel)
        if len(pages) >= 2 and pages[-1] < pages[0]:
            warnings.append(f"{rel}: 锚点页码倒序（{pages[0]} → {pages[-1]}）")
        inside = [p for p in range(start, end + 1) if p not in seen and 1 <= p <= page_count]
        if inside:
            warnings.append(f"{rel}: 文件范围 {start}-{end} 内缺锚点页：{inside[:20]}")

    # 被锚点覆盖不到的页，视为不转正文的页；与 build_book.py 的 skippedPages 约定一致。
    uncovered = {p for p in range(1, page_count + 1) if p not in covered_pages} if page_count else set()
    skipped_ranges = compact_ranges(uncovered)

    printed_offsets: Counter[int] = Counter()
    for phys, token in printed_pairs_all:
        if token.isdigit():
            diff = phys - int(token)
            if -500 < diff < 500:
                printed_offsets[diff] += 1
    printed_offset = None
    if printed_offsets:
        printed_offset = sorted(printed_offsets.items(), key=lambda kv: (-kv[1], abs(kv[0])))[0][0]
    else:
        old_offset = old.get("printedPageOffset")
        if isinstance(old_offset, int):
            printed_offset = old_offset

    book: dict = {
        "version": 2,
        "id": str(old.get("id") or "").strip() or "lunzhu2md-" + hashlib.sha1(f"{title}:{page_count}".encode("utf-8")).hexdigest()[:10],
        "title": title,
        "pdf": pdf_name,
        "originalPdf": original_name,
        "pageCount": page_count,
        "printedPageOffset": printed_offset,
        "writingMode": str(old.get("writingMode") or "horizontal-tb"),
        "indexNote": index_note,
        "files": entries,
    }
    if skipped_ranges:
        book["skippedPages"] = skipped_ranges
    # 保留 conventions 及其他调用方扩展字段
    for key, value in old.items():
        if key not in book and key not in {"version", "id", "title", "pdf", "originalPdf", "pageCount", "printedPageOffset", "writingMode", "indexNote", "files", "skippedPages"}:
            book[key] = value
    if "generator" not in book:
        book["generator"] = "pdf-book2md 0.2.0"
    return book, printed_pairs_all


def describe_file_diff(old_entries, new_entries) -> list[str]:
    old_map = {e.get("path"): e for e in old_entries if isinstance(e, dict) and e.get("path")}
    new_map = {e["path"]: e for e in new_entries}
    changes: list[str] = []
    for path in sorted(new_map):
        if path not in old_map:
            changes.append(f"新增文件：{path}（PDF 第 {new_map[path]['pdfPages'][0]}–{new_map[path]['pdfPages'][1]} 页）")
        elif old_map[path] != new_map[path]:
            changes.append(f"文件信息变化：{path}：{old_map[path]} → {new_map[path]}")
    for path in sorted(old_map):
        if path not in new_map:
            changes.append(f"移除文件：{path}")
    if [e.get("path") for e in old_entries if isinstance(e, dict)] != [e["path"] for e in new_entries]:
        if not changes:
            changes.append("files 列表顺序需要调整")
    return changes


def check_index_links(root: Path, index_note: str, warnings: list[str]) -> None:
    if not index_note:
        return
    index_path = root / index_note
    if not index_path.is_file():
        return
    text = index_path.read_text(encoding="utf-8")
    missing: list[str] = []
    for target in WIKI_LINK_RE.findall(text):
        target = target.strip()
        if not target or target.lower().endswith(".pdf"):
            continue
        filename = target if target.lower().endswith(".md") else target + ".md"
        if not (root / filename).is_file() and filename not in missing:
            missing.append(filename)
    if missing:
        warnings.append(f"{index_note} 里有链接指向不存在的文件（改名/删章后需同步改目录）：" + "、".join(missing[:20]) + (" …" if len(missing) > 20 else ""))


def process_book(root: Path, fix: bool) -> tuple[bool, bool]:
    """返回 (是否通过, 是否写过文件)。"""
    errors: list[str] = []
    warnings: list[str] = []
    book_json_path = root / "attachments" / "book.json"
    if not root.is_dir():
        print(f"FAIL：不是文件夹：{root}")
        return False, False

    existing: dict | None = None
    if book_json_path.is_file():
        try:
            loaded = json.loads(book_json_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
            else:
                errors.append("book.json 顶层不是 JSON 对象")
        except Exception as exc:
            errors.append(f"book.json 不是合法 JSON：{exc}")

    new_book, _ = compose_book(root, existing, errors, warnings)
    check_index_links(root, str(new_book.get("indexNote") or ""), warnings)

    changes: list[str] = []
    if existing is None:
        changes.append("缺少 book.json，将按现有文件新建")
    else:
        for field in ("pdf", "originalPdf", "pageCount", "printedPageOffset", "indexNote", "writingMode", "title", "id", "version"):
            if existing.get(field) != new_book.get(field):
                changes.append(f"{field}：{existing.get(field)!r} → {new_book.get(field)!r}")
        old_files = existing.get("files") if isinstance(existing.get("files"), list) else []
        if old_files != new_book["files"]:
            changes.extend(describe_file_diff(old_files, new_book["files"]))
            if not describe_file_diff(old_files, new_book["files"]):
                changes.append("files 需要更新")
        old_skipped_raw = existing.get("skippedPages")
        old_skipped = expand_ranges(old_skipped_raw, errors, "book.json.skippedPages")
        new_skipped = expand_ranges(new_book.get("skippedPages"), [], "新 skippedPages")
        if old_skipped != new_skipped:
            changes.append(
                f"skippedPages：{compact_ranges(old_skipped)} → {compact_ranges(new_skipped)}"
            )

    print(f"\n书文件夹：{root}")
    print(f"章节文件：{len(new_book['files'])} 个；pageCount={new_book.get('pageCount')}；"
          f"printedPageOffset={new_book.get('printedPageOffset')}；不转正文 {len(expand_ranges(new_book.get('skippedPages'), [], ''))} 页")

    if warnings:
        for w in warnings[:30]:
            print(f"  提示：{w}")
        if len(warnings) > 30:
            print(f"  …还有 {len(warnings) - 30} 条提示")

    if errors:
        for e in errors:
            print(f"  错误：{e}")

    if fix:
        if errors and not new_book.get("pdf"):
            print("  无法写入：缺少可确定的书籍信息")
            return False, False
        attachments = root / "attachments"
        attachments.mkdir(parents=True, exist_ok=True)
        book_json_path.write_text(json.dumps(new_book, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  已写入：{book_json_path}")
        if changes:
            print("  本次修正：")
            for c in changes[:40]:
                print(f"    - {c}")
        else:
            print("  book.json 原本就与当前文件一致，无需修改")
        if errors:
            return False, True
        print("  结果：PASS（book.json 已与当前 Markdown 同步）")
        return True, True

    if changes:
        print("  需要修正：")
        for c in changes[:40]:
            print(f"    - {c}")
        if len(changes) > 40:
            print(f"    …还有 {len(changes) - 40} 项")
    if errors:
        print("  结果：FAIL（加 --fix 可修正 book.json 中的差异，但上面的错误需先看说明）")
        return False, False
    if changes:
        print("  结果：需要修复。确认后运行：uv run --with pymupdf python sync_book.py <书文件夹> --fix")
        return False, False
    print("  结果：PASS（book.json 与当前文件一致）")
    return True, False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查并修复书文件夹的 attachments/book.json")
    parser.add_argument("book_dirs", nargs="+", help="书文件夹路径（可以一次给多个）")
    parser.add_argument("--fix", action="store_true", help="把检查结果写回 attachments/book.json")
    args = parser.parse_args(argv)

    all_ok = True
    for raw in args.book_dirs:
        ok, _ = process_book(Path(raw).resolve(), args.fix)
        all_ok = all_ok and ok
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())