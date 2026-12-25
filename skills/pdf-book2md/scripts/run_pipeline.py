#!/usr/bin/env python3
"""一条龙：文字层检测 → 需要时 OCR 生成文字层版本 → MinerU 转换 → 按 anchors.md 整理 → 自检 → 归档原始数据。

成品书文件夹（--out）只保留:
    分章 Markdown、<书名>.pdf（主用）、<书名>-原稿.pdf（有 OCR 时）、attachments/book.json、attachments/<笔记名>/图片

MinerU 原料、OCR 临时文件、过程报告放在书文件夹外的工作目录；成功后默认打包为
    <archive-dir>/<书名>-转换原始数据.zip
工作目录默认：<out 的上一级>/.pdf-book2md-work/<书名>/
归档默认：<out 的上一级>/_归档/

用法（在装好依赖的环境里跑）：
    uv run --with pymupdf --with requests --with ocrmypdf python run_pipeline.py \
        --pdf <原件.pdf> --out <书文件夹>

常用可选参数：
    --no-ocr           不做 OCR（例如原件已有文字层，或只想先验证 MinerU 转换）
    --skip-mineru      跳过 MinerU 调用，只用工作目录里已有的 MinerU 结果重新整理
    --chunk-pages 200  每片页数
    --start N --end M  只解析某段页码范围（测试用；此时自动跳过全量自检）
    --split auto|toc|titles|single
    --work-dir <目录>  指定工作目录（放 MinerU 原料与过程报告）
    --archive-dir <目录> 指定原始数据归档目录
    --no-archive       成功后不打包，直接删除工作目录（不建议，以后重做要重新花 MinerU 额度）
    --keep-work        成功后保留工作目录，不打包也不删除
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import book_card as bc

SCRIPTS = Path(__file__).resolve().parent


def run(script: str, *args: str) -> int:
    cmd = [sys.executable, str(SCRIPTS / script), *args]
    print("\n>>>", " ".join([script, *args]), flush=True)
    return subprocess.run(cmd).returncode


def derive_title(pdf: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    stem = pdf.stem
    if stem.endswith("-原稿"):
        return stem[: -len("-原稿")]
    return stem


def archive_work_dir(src_dir: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(src_dir.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(src_dir).as_posix())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PDF -> Obsidian 书文件夹整条流水线")
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--out", required=True, help="成品书文件夹")
    parser.add_argument("--no-ocr", action="store_true")
    parser.add_argument("--skip-mineru", action="store_true")
    parser.add_argument("--chunk-pages", type=int, default=200)
    parser.add_argument("--model", default="vlm", choices=["vlm", "pipeline"])
    parser.add_argument("--start", type=int)
    parser.add_argument("--end", type=int)
    parser.add_argument("--split", default="auto")
    parser.add_argument("--title")
    parser.add_argument("--work-dir", help="工作目录：放 MinerU 原始结果、OCR 临时文件与过程报告（默认在书文件夹外）")
    parser.add_argument("--archive-dir", help="原始数据归档目录（默认书文件夹同级的 _归档/）")
    parser.add_argument("--no-archive", action="store_true", help="成功后直接删除原始数据，不打包归档")
    parser.add_argument("--keep-work", action="store_true", help="成功后保留工作目录")
    parser.add_argument("--template", help="书籍卡模板路径（默认读 .env.local 的 PDF_BOOK2MD_TEMPLATE）")
    parser.add_argument("--metadata-json", help="补充元数据 JSON（author/publisher/published_date/edition/summary/tags/summaries）")
    parser.add_argument("--vault", help="用于扫描已有 doc_id 的知识库根目录（默认读 PDF_BOOK2MD_VAULT）")
    parser.add_argument("--doc-id-start", help="从指定编号开始分配 doc_id，例如 book-0043")
    args = parser.parse_args(argv)

    try:
        template_path, _ = bc.load_template(args.template)
    except bc.BookCardError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    pdf = Path(args.pdf).resolve()
    out = Path(args.out).resolve()
    title = derive_title(pdf, args.title)
    work_dir = Path(args.work_dir).resolve() if args.work_dir else (out.parent / ".pdf-book2md-work" / title).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    detect_run = subprocess.run(
        [sys.executable, str(SCRIPTS / "detect_text_layer.py"), str(pdf), "--json"],
        capture_output=True, text=True,
    )
    if detect_run.returncode != 0:
        print(detect_run.stderr, file=sys.stderr)
        return detect_run.returncode
    detect = json.loads(detect_run.stdout)
    status = detect["status"]
    print(f">>> 文字层检测：{detect['page_count']} 页，有文字 {detect['pages_with_text']} 页，状态 {status}", flush=True)
    text_layer = work_dir / f"{title}-OCR.pdf"
    if status in ("none", "partial") and not args.no_ocr:
        code = run("ocr_textlayer.py", str(pdf), "--out", str(text_layer))
        if code != 0:
            print("OCR 失败，已停止。", file=sys.stderr)
            return code
    elif status in ("none", "partial"):
        print("注意：PDF 缺文字层，但按参数跳过了 OCR。")

    mineru_dir = work_dir / "MinerU"
    if not args.skip_mineru:
        mineru_args = [str(pdf), "--out", str(mineru_dir), "--chunk-pages", str(args.chunk_pages), "--model", args.model]
        if args.start and args.end:
            mineru_args += ["--start", str(args.start), "--end", str(args.end)]
        code = run("mineru_convert.py", *mineru_args)
        if code != 0:
            print("MinerU 转换未全部完成，已停止。工作目录保留，可重跑续上。", file=sys.stderr)
            return code

    report_path = work_dir / "过程报告" / "转换报告.md"
    build_args = [
        "--pdf", str(pdf), "--mineru", str(mineru_dir), "--out", str(out),
        "--split", args.split, "--title", title, "--report", str(report_path),
        "--template", str(template_path),
    ]
    if args.metadata_json:
        build_args += ["--metadata-json", str(Path(args.metadata_json).resolve())]
    if args.vault:
        build_args += ["--vault", str(Path(args.vault).resolve())]
    if args.doc_id_start:
        build_args += ["--doc-id-start", args.doc_id_start]
    if text_layer.exists():
        build_args += ["--text-layer-pdf", str(text_layer)]
    code = run("build_book.py", *build_args)
    if code not in (0, 1):
        return code

    check_args = [str(out), "--template", str(template_path)]
    if args.vault:
        check_args += ["--vault", str(Path(args.vault).resolve())]
    code = run("check_book.py", *check_args)
    if code != 0:
        print(f"自检未通过，工作目录保留在：{work_dir}", file=sys.stderr)
        return code

    if args.keep_work:
        print(f"\n>>> 原始数据保留在工作目录：{work_dir}")
        return 0
    if args.no_archive:
        shutil.rmtree(work_dir, ignore_errors=True)
        print(f"\n>>> 已按要求删除工作目录：{work_dir}")
        return 0
    if args.start and args.end:
        print(f"\n>>> 试跑（只解析部分页）不归档；工作目录保留：{work_dir}")
        return 0
    archive_dir = Path(args.archive_dir).resolve() if args.archive_dir else (out.parent / "_归档").resolve()
    zip_path = archive_dir / f"{title}-转换原始数据.zip"
    archive_work_dir(work_dir, zip_path)
    shutil.rmtree(work_dir, ignore_errors=True)
    print(f"\n>>> 原始数据已归档：{zip_path}（{zip_path.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"    成品书文件夹：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())