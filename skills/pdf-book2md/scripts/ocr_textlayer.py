#!/usr/bin/env python3
"""用 OCRmyPDF（Tesseract 引擎）为扫描版 PDF 生成文字层副本。

原 PDF 不动，输出一份「原页图像 + 不可见文字层」的新 PDF：
    <原文件名>-OCR.pdf

用法：
    uv run --with ocrmypdf python ocr_textlayer.py <原件.pdf> [--out <副本.pdf>] [--lang chi_sim+chi_tra]

说明：
    - 默认 --skip-text：已有文字的页跳过，只识别没有文字的页（部分扫描的书也适用）。
    - --force-ocr：全部页重新 OCR，覆盖原有文字层。
    - Tesseract 引擎默认在 PATH 或 C:\\Program Files\\Tesseract-OCR 里找；
      中文语言包在技能的 assets/tessdata 目录（chi_sim / chi_tra / eng / osd）。
    - 支持断点重跑：输出文件已存在且非空时，默认跳过（--overwrite 可强制重做）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
BUNDLED_TESSDATA = SKILL_DIR / "assets" / "tessdata"
DEFAULT_TESSERACT_DIRS = [
    Path(r"C:\Program Files\Tesseract-OCR"),
    Path(r"C:\Users") / os.environ.get("USERNAME", "") / r"AppData\Local\Programs\Tesseract-OCR",
]


def find_tesseract() -> Path | None:
    exe = shutil.which("tesseract")
    if exe:
        return Path(exe)
    for folder in DEFAULT_TESSERACT_DIRS:
        candidate = folder / ("tesseract.exe" if os.name == "nt" else "tesseract")
        if candidate.exists():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OCR 生成 PDF 文字层副本")
    parser.add_argument("pdf", help="原件 PDF 路径（只读）")
    parser.add_argument("--out", help="输出副本路径，默认与原件同目录的 <原文件名>-OCR.pdf")
    parser.add_argument("--lang", default="chi_sim+chi_tra", help="Tesseract 语言（默认 chi_sim+chi_tra）")
    parser.add_argument("--jobs", type=int, default=0, help="并行进程数，0 表示自动")
    parser.add_argument("--force-ocr", action="store_true", help="所有页强制重新 OCR（覆盖原文字层）")
    parser.add_argument("--timeout", type=int, default=300, help="每页 Tesseract 超时秒数（默认 300）")
    parser.add_argument("--overwrite", action="store_true", help="输出副本已存在时覆盖重做")
    parser.add_argument("--tessdata-dir", help="自定义 tessdata 目录")
    args = parser.parse_args(argv)

    src = Path(args.pdf).resolve()
    if not src.exists():
        print(f"找不到 PDF：{src}", file=sys.stderr)
        return 2
    out = Path(args.out).resolve() if args.out else src.with_name(f"{src.stem}-OCR.pdf")
    if out == src:
        print("输出路径不能和原件相同", file=sys.stderr)
        return 2
    if out.exists() and out.stat().st_size > 0 and not args.overwrite:
        print(f"文字层副本已存在，跳过 OCR：{out}")
        return 0

    tesseract = find_tesseract()
    if tesseract is None:
        print("未找到 Tesseract。Windows 可运行：winget install UB-Mannheim.TesseractOCR", file=sys.stderr)
        return 3

    env = os.environ.copy()
    tessdata = Path(args.tessdata_dir).resolve() if args.tessdata_dir else BUNDLED_TESSDATA
    if tessdata.is_dir():
        env["TESSDATA_PREFIX"] = str(tessdata)
    env["PATH"] = str(tesseract.parent) + os.pathsep + env.get("PATH", "")

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out.with_name(out.name + ".part.pdf")
    if tmp_out.exists():
        tmp_out.unlink()

    cmd = [
        sys.executable, "-m", "ocrmypdf",
        "--skip-text" if not args.force_ocr else "--force-ocr",
        "--language", args.lang,
        "--output-type", "pdf",
        "--optimize", "0",
        "--tesseract-timeout", str(args.timeout),
    ]
    if args.jobs and args.jobs > 0:
        cmd += ["--jobs", str(args.jobs)]
    cmd += [str(src), str(tmp_out)]

    print(f"开始 OCR：{src.name} -> {out.name}（语言 {args.lang}，引擎 {tesseract}）", flush=True)
    started = time.time()
    proc = subprocess.run(cmd, env=env)
    elapsed = time.time() - started
    if proc.returncode != 0 or not tmp_out.exists():
        print(f"OCRmyPDF 失败，退出码 {proc.returncode}，用时 {elapsed:.0f} 秒", file=sys.stderr)
        if tmp_out.exists():
            tmp_out.unlink()
        return proc.returncode or 1
    if out.exists():
        out.unlink()
    tmp_out.rename(out)
    print(f"完成：{out}（{out.stat().st_size / 1024 / 1024:.1f} MB，用时 {elapsed:.0f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())