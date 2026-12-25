#!/usr/bin/env python3
"""检查新方案书文件夹是否符合 references/anchors.md。

成品结构：
    <书名>/
      ├─ 00-可跳转目录.md、01-xxx.md …
      ├─ <书名>.pdf            主用 PDF（有 OCR 文字层时是文字层版本，否则原件）
      ├─ <书名>-原稿.pdf       有 OCR 文字层时的原始底稿
      ├─ 读书笔记/              疑字清单、AI 校注与疑字图
      │    ├─ <书名>_疑字清单.md
      │    ├─ <书名>_AI校注.md
      │    └─ 疑字图/C00012.png …
      └─ attachments/
           ├─ book.json
           └─ <笔记名>/image-001.jpg …

用法：
    uv run python check_book.py <书文件夹> [--allow-partial]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PAGE_RE = re.compile(r"<!--pdf-page\.(\d+)-->")
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
PDF_FIELD_RE = re.compile(r"^pdf\s*:\s*[\"']?\[\[(.+?)\]\][\"']?\s*$", re.M)
IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
IMAGE_HTML_RE = re.compile(r"<img\b[^>]*?\bsrc=[\"']([^\"']+)[\"']", re.IGNORECASE)
IMAGE_NAME_RE = re.compile(r"^image-\d{3,}\.[A-Za-z0-9]+$")


def body_after_frontmatter(text: str) -> str:
    match = FRONTMATTER_RE.match(text)
    return text[match.end():] if match else text


def image_refs(text: str) -> list[str]:
    refs = [m.group(1).strip().strip("<>") for m in IMAGE_MD_RE.finditer(text)]
    refs += [m.group(1).strip() for m in IMAGE_HTML_RE.finditer(text)]
    return [ref for ref in refs if ref and not ref.startswith(("http://", "https://", "data:", "obsidian://"))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验新方案书文件夹")
    parser.add_argument("book_dir")
    parser.add_argument("--allow-partial", action="store_true", help="允许未覆盖全书（试跑用）")
    args = parser.parse_args(argv)

    root = Path(args.book_dir).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    book_json_path = root / "attachments" / "book.json"
    if not book_json_path.exists():
        print(f"FAIL: 缺少 {book_json_path}", file=sys.stderr)
        return 1
    for legacy in (root / "_数据", root / "images"):
        if legacy.exists():
            errors.append(f"成品书文件夹里不应再保留 {legacy.name}/（原始数据请另行归档；旧图片应已迁入 attachments/<笔记名>/）")

    book = json.loads(book_json_path.read_text(encoding="utf-8"))
    book_title = str(book.get("title") or root.name)

    # 根目录只放书本身：PDF、章节/目录 Markdown、读书笔记/、attachments/
    allowed_root_dirs = {"attachments", "读书笔记"}
    for child in root.iterdir():
        if child.name.startswith("."):
            continue
        if child.is_dir():
            if child.name not in allowed_root_dirs:
                errors.append(f"根目录不应有子目录 {child.name}/（书 PDF、章节 Markdown、00-可跳转目录 以外的文件请放到 读书笔记/）")
        elif child.suffix.lower() not in {".pdf", ".md"}:
            errors.append(f"根目录不应有文件 {child.name}（书 PDF、章节 Markdown、00-可跳转目录 以外的文件请放到 读书笔记/）")

    # 读书笔记/：疑字清单与校注按 <书名>_疑字清单.md、<书名>_AI校注.md 命名
    notes_dir = root / "读书笔记"
    if notes_dir.is_dir():
        for child in notes_dir.iterdir():
            if child.name.startswith(".") or child.is_dir() or child.suffix.lower() != ".md":
                continue
            if child.name.endswith("疑字清单.md") and child.name != f"{book_title}_疑字清单.md":
                errors.append(f"疑字清单命名不对：读书笔记/{child.name}，应为 读书笔记/{book_title}_疑字清单.md")
            if child.name.endswith("AI校注.md") and child.name != f"{book_title}_AI校注.md":
                errors.append(f"AI 校注命名不对：读书笔记/{child.name}，应为 读书笔记/{book_title}_AI校注.md")
        pictures = notes_dir / "疑字图"
        if pictures.is_dir():
            for child in pictures.iterdir():
                if child.is_file() and not re.match(r"^[A-Za-z]\d{3,}[^/]*\.(png|jpg|jpeg|webp)$", child.name, re.I):
                    warnings.append(f"读书笔记/疑字图/{child.name} 不是编号截图（如 C00012.png）")
    page_count = book.get("pageCount")
    if not isinstance(page_count, int) or page_count <= 0:
        errors.append("book.json 缺少有效的 pageCount")
        page_count = 0

    skipped_pages: set[int] = set()
    raw_skipped = book.get("skippedPages", [])
    if not isinstance(raw_skipped, list):
        errors.append("book.json 的 skippedPages 应为 [[起始页, 结束页], ...] 数组")
        raw_skipped = []
    for item in raw_skipped:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not all(isinstance(v, int) for v in item)
        ):
            errors.append(f"book.json 的 skippedPages 条目格式不对：{item!r}（应为 [起始页, 结束页]）")
            continue
        start, end = item
        if start < 1 or end < start or (page_count and end > page_count):
            errors.append(f"book.json 的 skippedPages 范围越界或倒序：{item!r}")
            continue
        skipped_pages.update(range(start, end + 1))

    for field in ("version", "id", "title", "pdf", "pageCount", "writingMode", "files"):
        if field not in book:
            errors.append(f"book.json 缺少字段 {field}")

    pdf_name = str(book.get("pdf", ""))
    pdf_ref = root / pdf_name
    if not pdf_ref.exists():
        errors.append(f"book.json 的 pdf 指向不存在的文件：{pdf_name}")
    original_name = str(book.get("originalPdf") or pdf_name)
    if not (root / original_name).exists():
        errors.append(f"book.json 的 originalPdf 指向不存在的文件：{original_name}")
    if pdf_ref.exists() and root.joinpath(original_name).exists():
        if pdf_name == original_name:
            pass
        elif original_name.endswith("-原稿.pdf"):
            pass
        else:
            warnings.append(f"originalPdf 不是 -原稿.pdf：{original_name}")
    for extra_pdf in root.glob("*.pdf"):
        if extra_pdf.name not in {pdf_name, original_name}:
            warnings.append(f"书文件夹里还有没登记的 PDF：{extra_pdf.name}")

    entries = book.get("files", [])
    if not entries:
        errors.append("book.json 的 files 为空")

    def check_frontmatter(path: Path, label: str) -> str:
        text = path.read_text(encoding="utf-8")
        fm = FRONTMATTER_RE.match(text)
        if not fm:
            errors.append(f"{label}: 缺少 frontmatter")
        else:
            pdf_match = PDF_FIELD_RE.search(fm.group(1))
            if not pdf_match:
                errors.append(f"{label}: frontmatter 缺少 pdf: \"[[...]]\"")
            else:
                link = pdf_match.group(1)
                if not (root / link).exists() and not list(root.glob(Path(link).name)):
                    errors.append(f"{label}: frontmatter pdf 指向不存在的文件 {link}")
                elif Path(link).name != pdf_name:
                    errors.append(f"{label}: frontmatter pdf 应指向 {pdf_name}，实际 {link}")
        return text

    index_note = book.get("indexNote")
    if index_note:
        index_path = root / index_note
        if not index_path.exists():
            errors.append(f"book.json 的 indexNote 不存在：{index_note}")
        else:
            check_frontmatter(index_path, index_note)

    all_pages: list[int] = []
    file_pages: dict[str, list[int]] = {}
    referenced_images: set[Path] = set()
    prev_end = 0
    for entry in entries:
        rel = entry["path"] if isinstance(entry, dict) else str(entry)
        path = root / rel
        if not path.exists():
            errors.append(f"files 里的文件不存在：{rel}")
            continue
        text = check_frontmatter(path, rel)
        body = body_after_frontmatter(text)
        pages = [int(m.group(1)) for m in PAGE_RE.finditer(body)]
        file_pages[rel] = pages
        if not pages:
            errors.append(f"{rel}: 正文里没有任何 <!--pdf-page.N--> 锚点")
            continue
        first = pages[0]
        seen: set[int] = set()
        for idx, page in enumerate(pages):
            if page in seen:
                if not (idx == 0 or (idx == 1 and pages[0] == page)):
                    errors.append(f"{rel}: 物理页 {page} 在同一文件里重复出现")
            seen.add(page)
            if page < 1 or page > page_count:
                errors.append(f"{rel}: 锚点页码 {page} 超出全书 1–{page_count}")
        for a, b in zip(pages, pages[1:]):
            if b < a:
                warnings.append(f"{rel}: 锚点页码倒序 {a} → {b}（照实保留，仅提示）")
        derived = [min(pages), max(pages)]
        listed = entry.get("pdfPages") if isinstance(entry, dict) else None
        if listed != derived:
            warnings.append(f"{rel}: book.json 的 pdfPages {listed} 与正文锚点范围 {derived} 不一致")
        if first < prev_end:
            errors.append(f"{rel}: 起始页 {first} 小于上一文件末页 {prev_end}")
        prev_end = max(prev_end, max(pages))
        all_pages.extend(pages)

        # 图片：本篇笔记的图必须在 attachments/<笔记名>/ 下，按 image-001… 命名，且文件真实存在
        stem = path.stem
        expected_prefix = f"attachments/{stem}/"
        for ref in image_refs(text):
            normalized = ref.replace("\\", "/")
            if not normalized.startswith(expected_prefix):
                errors.append(f"{rel}: 图片链接应写成 {expected_prefix}image-XXX.ext，实际是 {ref}")
                continue
            image_path = (root / normalized).resolve()
            referenced_images.add(image_path)
            if not image_path.exists():
                errors.append(f"{rel}: 图片不存在：{ref}")
                continue
            if not IMAGE_NAME_RE.match(image_path.name):
                warnings.append(f"{rel}: 图片文件名不是 image-001.jpg 这种编号形式：{image_path.name}")
            if image_path.parent != (root / "attachments" / stem).resolve():
                errors.append(f"{rel}: 图片没放在自己的文件夹 attachments/{stem}/ 下：{ref}")

    attachments_dir = root / "attachments"
    if attachments_dir.is_dir():
        note_stems = {Path(entry["path"] if isinstance(entry, dict) else str(entry)).stem for entry in entries if isinstance(entry, dict) and entry.get("path")}
        for child in attachments_dir.iterdir():
            if child.is_file():
                continue
            if child.name not in note_stems:
                warnings.append(f"attachments/{child.name}/ 没有对应的笔记文件")
                continue
            for image in child.iterdir():
                if image.is_file() and image.resolve() not in referenced_images:
                    warnings.append(f"attachments/{child.name}/{image.name} 正文里没引用")

    counts: dict[int, int] = {}
    for p in all_pages:
        counts[p] = counts.get(p, 0) + 1
    for p in range(1, page_count + 1):
        if p in skipped_pages:
            if counts.get(p, 0) > 0:
                warnings.append(f"第 {p} 页登记为不转正文（skippedPages），但正文里仍出现了锚点")
            continue
        if counts.get(p, 0) == 0 and not args.allow_partial:
            errors.append(f"第 {p} 页没有任何锚点")
    for p, c in counts.items():
        if c > 1:
            occ_files = [f for f, pages in file_pages.items() if p in pages]
            ok_files = len(occ_files) == c and all(file_pages[f][0] == p for f in occ_files[1:])
            if not ok_files:
                errors.append(f"物理页 {p} 出现 {c} 次（不是合法的续页锚点）")
            else:
                warnings.append(f"物理页 {p} 在 {len(occ_files)} 个文件里出现（续页锚点，合法）")

    print(f"书文件夹：{root}")
    print(f"页数：{page_count}（不转正文 {len(skipped_pages)} 页），章节文件：{len(entries)}，锚点出现总次数：{len(all_pages)}，引用图片：{len(referenced_images)} 张")
    print(f"PDF：主用 {pdf_name}；原始底稿 {original_name}；book.json：attachments/book.json")
    for w in warnings[:30]:
        print(f"  提示：{w}")
    if len(warnings) > 30:
        print(f"  …还有 {len(warnings) - 30} 条提示")
    if errors:
        print(f"FAIL：{len(errors)} 个问题")
        for e in errors[:40]:
            print(f"  错误：{e}")
        return 1
    print("PASS：新目录结构、锚点覆盖、frontmatter、book.json、图片链接均符合约定")
    return 0


if __name__ == "__main__":
    sys.exit(main())