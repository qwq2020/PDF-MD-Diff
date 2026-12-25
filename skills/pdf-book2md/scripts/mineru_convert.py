#!/usr/bin/env python3
"""调用 MinerU 精准解析 API，把 PDF 转成结构化结果（Markdown 中间产物）。

MinerU 精准解析单次最多 200 页 / 200MB，本脚本自动：
    1. 用 PyMuPDF 把原 PDF 按每 --chunk-pages 页物理切成临时分片（原 PDF 不动）；
    2. 走 /api/v4/file-urls/batch：申请上传链接 -> PUT 上传 -> 系统自动提交任务；
    3. 轮询 /api/v4/extract-results/batch/{batch_id}，完成后下载并解压 zip；
    4. 把所有分片的 layout.json 合并成 merged_layout.json（页码换算成全书物理页），
       图片汇总到 images/，并写 manifest.json 支持断点续跑。

密钥从环境变量 MINERU 读取（Windows 下也会回退读注册表里的用户/系统环境变量），不写进任何文件。

用法：
    uv run --with pymupdf --with requests python mineru_convert.py <file.pdf> --out <工作目录>/MinerU

可选 --start / --end 只跑某段页码（测试用，例如 --start 30 --end 33）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

import requests

API_BASE = "https://mineru.net/api/v4"
MAX_CHUNK_PAGES = 200
MAX_CHUNK_BYTES = 200 * 1024 * 1024


def get_token() -> str:
    token = os.environ.get("MINERU", "").strip()
    if token:
        return token
    if os.name == "nt":
        try:
            import winreg

            for root, path in [
                (winreg.HKEY_CURRENT_USER, "Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ]:
                try:
                    with winreg.OpenKey(root, path) as key:
                        value, _ = winreg.QueryValueEx(key, "MINERU")
                        if value and str(value).strip():
                            return str(value).strip()
                except OSError:
                    continue
        except Exception:
            pass
    raise SystemExit("未找到环境变量 MINERU（MinerU API Token）。请先设置：setx MINERU <你的token>")


def headers(token: str) -> dict:
    return {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}


def api_post(token: str, path: str, body: dict) -> dict:
    resp = requests.post(API_BASE + path, headers=headers(token), json=body, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"MinerU 接口失败：code={data.get('code')} msg={data.get('msg')} trace={data.get('trace_id')}")
    return data


def api_get(token: str, path: str) -> dict:
    resp = requests.get(API_BASE + path, headers={"Authorization": f"Bearer {token}"}, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"MinerU 接口失败：code={data.get('code')} msg={data.get('msg')} trace={data.get('trace_id')}")
    return data


def save_manifest(manifest_path: Path, manifest: dict) -> None:
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(manifest_path)


def make_chunks(pdf: Path, work: Path, chunks: list[dict]) -> None:
    import pymupdf

    src = pymupdf.open(str(pdf))
    for chunk in chunks:
        folder = work / "chunks" / chunk["id"]
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / "chunk.pdf"
        if part.exists() and part.stat().st_size > 0:
            continue
        doc = pymupdf.open()
        doc.insert_pdf(src, from_page=chunk["start"] - 1, to_page=chunk["end"] - 1)
        doc.save(str(part))
        doc.close()
        if part.stat().st_size > MAX_CHUNK_BYTES:
            raise SystemExit(f"分片 {chunk['id']} 超过 200MB，请减小 --chunk-pages")


def submit_pending(token: str, work: Path, manifest: dict, args) -> None:
    pending = [c for c in manifest["chunks"] if c["status"] in ("pending", "retry")]
    if not pending:
        return
    make_chunks(Path(manifest["pdf"]), work, pending)
    # 每次申请最多 50 个上传链接
    for offset in range(0, len(pending), 20):
        group = pending[offset:offset + 20]
        body = {
            "files": [
                {
                    "name": f"{manifest['book']}_{c['id']}.pdf",
                    "is_ocr": bool(args.is_ocr),
                    "data_id": f"pdfbook2md-{c['id']}",
                }
                for c in group
            ],
            "model_version": args.model,
            "language": args.language,
            "enable_table": not args.no_table,
            "enable_formula": not args.no_formula,
        }
        result = api_post(token, "/file-urls/batch", body)
        batch_id = result["data"]["batch_id"]
        urls = result["data"]["file_urls"]
        print(f"申请上传链接成功：batch_id={batch_id}，分片 {group[0]['id']}..{group[-1]['id']}", flush=True)
        for chunk, url in zip(group, urls):
            part = work / "chunks" / chunk["id"] / "chunk.pdf"
            size = part.stat().st_size
            with part.open("rb") as handle:
                put = requests.put(url, data=handle, timeout=600)
            if put.status_code != 200:
                raise RuntimeError(f"分片 {chunk['id']} 上传失败：HTTP {put.status_code} {put.text[:200]}")
            chunk["status"] = "submitted"
            chunk["batch_id"] = batch_id
            chunk["data_id"] = f"pdfbook2md-{chunk['id']}"
            chunk["bytes"] = size
            print(f"  已上传 {chunk['id']}（{size / 1024 / 1024:.1f} MB）", flush=True)
            save_manifest(work / "manifest.json", manifest)


def poll_batches(token: str, work: Path, manifest: dict, args) -> bool:
    deadline = time.time() + args.timeout
    while True:
        active = [c for c in manifest["chunks"] if c["status"] == "submitted"]
        if not active:
            return True
        batches = sorted({c["batch_id"] for c in active})
        for batch_id in batches:
            result = api_get(token, f"/extract-results/batch/{batch_id}")
            entries = result.get("data", {}).get("extract_result") or []
            by_data_id = {e.get("data_id"): e for e in entries if e.get("data_id")}
            for chunk in [c for c in active if c["batch_id"] == batch_id]:
                entry = by_data_id.get(chunk["data_id"])
                if entry is None:
                    # 没有 data_id 时按提交顺序兜底匹配同一批次里的分片
                    same_batch = [c for c in manifest["chunks"] if c.get("batch_id") == batch_id]
                    idx = same_batch.index(chunk)
                    entry = entries[idx] if idx < len(entries) else None
                if not entry:
                    continue
                state = entry.get("state")
                if state == "done" and entry.get("full_zip_url"):
                    folder = work / "chunks" / chunk["id"]
                    zip_path = folder / "raw.zip"
                    print(f"  分片 {chunk['id']} 解析完成，下载结果…", flush=True)
                    download = requests.get(entry["full_zip_url"], timeout=600)
                    download.raise_for_status()
                    zip_path.write_bytes(download.content)
                    raw_dir = folder / "raw"
                    if raw_dir.exists():
                        shutil.rmtree(raw_dir)
                    raw_dir.mkdir(parents=True)
                    with zipfile.ZipFile(zip_path) as zf:
                        zf.extractall(raw_dir)
                    chunk["status"] = "done"
                    chunk["zip"] = str(zip_path.relative_to(work))
                    chunk["err_msg"] = ""
                    save_manifest(work / "manifest.json", manifest)
                elif state == "failed":
                    chunk["err_msg"] = entry.get("err_msg") or "解析失败"
                    chunk["tries"] = chunk.get("tries", 0) + 1
                    chunk["status"] = "retry" if chunk["tries"] < args.max_retries else "failed"
                    print(f"  分片 {chunk['id']} 失败：{chunk['err_msg']}（第 {chunk['tries']} 次）", file=sys.stderr, flush=True)
                    save_manifest(work / "manifest.json", manifest)
                else:
                    progress = entry.get("extract_progress") or {}
                    if progress:
                        print(f"  分片 {chunk['id']}：{state} {progress.get('extracted_pages')}/{progress.get('total_pages')}", flush=True)
        if all(c["status"] in ("done", "failed") for c in manifest["chunks"]):
            return True
        if time.time() > deadline:
            print("轮询超时；已完成的分片已保存，可稍后用同样的命令续跑。", file=sys.stderr)
            return False
        time.sleep(args.poll)


def merge_results(work: Path, manifest: dict) -> None:
    pages: list[dict] = []
    images_dir = work / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    full_md_parts: list[str] = []
    for chunk in manifest["chunks"]:
        raw_dir = work / "chunks" / chunk["id"] / "raw"
        layout_files = list(raw_dir.rglob("layout.json"))
        if not layout_files:
            raise RuntimeError(f"分片 {chunk['id']} 的原始结果里没有 layout.json")
        layout = json.loads(layout_files[0].read_text(encoding="utf-8"))
        offset = chunk["start"] - 1
        for local_idx, page in enumerate(layout.get("pdf_info", [])):
            page = dict(page)
            page["page_idx"] = offset + local_idx
            pages.append(page)
        for image in (raw_dir / "images").glob("*"):
            if image.is_file():
                shutil.copy2(image, images_dir / image.name)
        md_file = raw_dir / "full.md"
        if md_file.exists():
            full_md_parts.append(md_file.read_text(encoding="utf-8"))
    pages.sort(key=lambda p: p.get("page_idx", 0))
    merged = {"pdf_info": pages, "source": "pdf-book2md merged from MinerU chunks"}
    (work / "merged_layout.json").write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    (work / "merged_full.md").write_text("\n\n".join(full_md_parts), encoding="utf-8")
    print(f"已合并 {len(pages)} 页 -> {work / 'merged_layout.json'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MinerU 精准解析（自动分片 + 断点续跑）")
    parser.add_argument("pdf", help="PDF 原件路径")
    parser.add_argument("--out", required=True, help="MinerU 产物目录（通常是 <工作目录>/MinerU）")
    parser.add_argument("--chunk-pages", type=int, default=MAX_CHUNK_PAGES, help="每片页数（上限 200）")
    parser.add_argument("--model", default="vlm", choices=["vlm", "pipeline"], help="模型（默认 vlm，推荐）")
    parser.add_argument("--language", default="ch", help="文档语言（默认 ch）")
    parser.add_argument("--start", type=int, help="只解析从第 start 页起（测试用）")
    parser.add_argument("--end", type=int, help="只解析到第 end 页止（测试用）")
    parser.add_argument("--poll", type=int, default=10, help="轮询间隔秒数（默认 10）")
    parser.add_argument("--timeout", type=int, default=7200, help="等待解析完成的最长秒数（默认 7200）")
    parser.add_argument("--max-retries", type=int, default=2, help="单个分片失败最多重试次数")
    parser.add_argument("--is-ocr", dest="is_ocr", action="store_true", default=True)
    parser.add_argument("--no-ocr", dest="is_ocr", action="store_false")
    parser.add_argument("--no-table", action="store_true", help="关闭表格识别")
    parser.add_argument("--no-formula", action="store_true", help="关闭公式识别")
    parser.add_argument("--only-merge", action="store_true", help="不调接口，只把已完成分片重新合并")
    args = parser.parse_args(argv)

    import pymupdf

    pdf = Path(args.pdf).resolve()
    if not pdf.exists():
        raise SystemExit(f"找不到 PDF：{pdf}")
    work = Path(args.out).resolve()
    work.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(str(pdf))
    page_count = doc.page_count
    doc.close()
    if args.chunk_pages > MAX_CHUNK_PAGES:
        raise SystemExit(f"--chunk-pages 不能超过 {MAX_CHUNK_PAGES}（MinerU 单次页数上限）")

    manifest_path = work / "manifest.json"
    if args.only_merge:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        merge_results(work, manifest)
        return 0

    token = get_token()
    manifest = None
    if manifest_path.exists():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            same = (
                Path(old.get("pdf", "")) == pdf
                and old.get("page_count") == page_count
                and old.get("chunk_pages") == args.chunk_pages
                and old.get("model") == args.model
                and old.get("range") == [args.start or 1, args.end or page_count]
            )
            if same:
                manifest = old
                print(f"检测到未完成的进度，续跑：{manifest_path}")
        except Exception:
            manifest = None
    if manifest is None:
        first_page = args.start or 1
        last_page = args.end or page_count
        if not (1 <= first_page <= last_page <= page_count):
            raise SystemExit(f"页码范围不合法：start={args.start} end={args.end}，全书共 {page_count} 页")
        chunks = []
        index = 0
        page = first_page
        while page <= last_page:
            index += 1
            end = min(page + args.chunk_pages - 1, last_page)
            chunks.append({
                "id": f"{index:03d}",
                "start": page,
                "end": end,
                "status": "pending",
                "batch_id": None,
                "data_id": None,
                "zip": None,
                "err_msg": "",
                "tries": 0,
            })
            page = end + 1
        manifest = {
            "pdf": str(pdf),
            "book": pdf.stem,
            "page_count": page_count,
            "range": [first_page, last_page],
            "chunk_pages": args.chunk_pages,
            "model": args.model,
            "language": args.language,
            "chunks": chunks,
        }
        save_manifest(manifest_path, manifest)
        print(f"PDF 共 {page_count} 页，切成 {len(chunks)} 片（每片 ≤ {args.chunk_pages} 页）")

    if any(c["status"] in ("retry", "pending") for c in manifest["chunks"]):
        submit_pending(token, work, manifest, args)
    ok = poll_batches(token, work, manifest, args)
    failed = [c for c in manifest["chunks"] if c["status"] != "done"]
    if failed:
        print(f"还有 {len(failed)} 片未完成：{[(c['id'], c['status'], c.get('err_msg')) for c in failed]}", file=sys.stderr)
        if not ok:
            return 4
        return 3
    merge_results(work, manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main())