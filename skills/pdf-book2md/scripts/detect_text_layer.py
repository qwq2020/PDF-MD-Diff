#!/usr/bin/env python3
"""检测 PDF 是否带文字层。

用法：
    uv run --with pymupdf python detect_text_layer.py <file.pdf> [--json] [--min-chars 10]

状态：
    full    每一页都有可用文字
    partial 部分页有文字（其余页需要 OCR）
    none    所有页都没有文字（纯扫描件）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def count_chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def inspect(pdf_path: str | Path, min_chars: int = 10) -> dict:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    pages = []
    for index, page in enumerate(doc, start=1):
        text = page.get_text("text") or ""
        chars = count_chars(text)
        pages.append({"page": index, "chars": chars, "has_text": chars >= min_chars})
    page_count = len(pages)
    with_text = sum(1 for item in pages if item["has_text"])
    if page_count == 0:
        status = "empty"
    elif with_text == page_count:
        status = "full"
    elif with_text == 0:
        status = "none"
    else:
        status = "partial"
    return {
        "pdf": str(Path(pdf_path).resolve()),
        "page_count": page_count,
        "pages_with_text": with_text,
        "status": status,
        "min_chars": min_chars,
        "pages_without_text": [item["page"] for item in pages if not item["has_text"]],
        "pages": pages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检测 PDF 文字层")
    parser.add_argument("pdf", help="PDF 文件路径")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--min-chars", type=int, default=10, help="一页至少多少个非空白字符才算有文字（默认 10）")
    args = parser.parse_args(argv)

    result = inspect(args.pdf, args.min_chars)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    labels = {"full": "每页都有文字层", "partial": "部分页没有文字层", "none": "纯扫描件（没有文字层）", "empty": "空 PDF"}
    print(f"文件：{result['pdf']}")
    print(f"页数：{result['page_count']}，有文字的页：{result['pages_with_text']}")
    print(f"状态：{result['status']}（{labels.get(result['status'], result['status'])}）")
    missing = result["pages_without_text"]
    if missing:
        preview = "、".join(str(p) for p in missing[:30])
        more = "" if len(missing) <= 30 else f" 等共 {len(missing)} 页"
        print(f"需要 OCR 的页：{preview}{more}")
    return 0


if __name__ == "__main__":
    sys.exit(main())