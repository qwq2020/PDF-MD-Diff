#!/usr/bin/env python3
"""生成 / 更新一本《读书笔记/<书名>_疑字清单.md》，严格照 references/anchors.md 第六节。

只写疑字清单（以及读取候选里提到的疑字图是否存在），不动 `<书名>_AI校注.md`。

候选 JSON（UTF-8）可以是数组，也可以是 {"candidates": [...]}。每项字段：
    id         编号，全书唯一（如 C00012）；省略时自动续编 C00001…
    kind       类别：字 / 标点 / 整段 / 成片 / 注数 / 注号 / 标题 / 表格 …（可省，默认「字」）
    file       笔记文件，相对书文件夹（如 01-中國之舊史.md）
    page       物理页 N（整数）；定位不到具体位置时省略或 null，只写「PDF 第 N 页」不写链接
    text       正文里现在的字（1–4 字；漏读为空串）
    ctx        含现字的上下文（前约 6 字 + 现字 + 后约 6 字，不跨锚点、不跨段）
    before     展示用前文（可省：有 ctx 与 text 时自动从 ctx 截出）
    after      展示用后文（可省：同上）
    readings   别家读法：[{"source": "VL", "text": "辟"}]，或 {"VL": "辟"}；没读出写 ""
    note       说明（可省）
    image      原页截图：文件名（默认到 读书笔记/疑字图/<id>.png 找）或相对书文件夹的路径；
               省略时若 读书笔记/疑字图/<id>.png 存在就自动引用

写法：
    - [ ] `C00012` [PDF 第 62 页](obsidian://pdf-md-diff?...) · 字 · 前文【现字】后文 ／ VL 作【读法】（说明）
      ![[<库内路径>/读书笔记/疑字图/C00012.png]]

重新生成时保留：
- 同编号条目的勾选框、` · 判定作【…】` / ` · 存疑（…）` 记号和截图行；
- 已勾或有判定/存疑记号、但这次不再列出的旧条目，原样留下。

用法：
    uv run python doubts.py <书文件夹> --candidates 候选.json [--out 清单.md] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

LIST_SUFFIX = "_疑字清单.md"
NOTES_DIR = "读书笔记"
PICTURE_DIR = "疑字图"

ITEM_RE = re.compile(r"^(\s*)- \[([ xX])\] (.*)$")
LINK_RE = re.compile(r"\]\((obsidian://pdf-md-diff\?[^)\s]+)\)")
ID_RE = re.compile(r"`([^`]+)`")
DECIDED_RE = re.compile(r" · 判定作【(.*?)】（[^）]*）")
DOUBT_RE = re.compile(r" · 存疑（[^）]*）")
PAGE_HEADING_RE = re.compile(r"^##\s+PDF 第\s*(\d+)\s*页\s*$")
IMAGE_RE = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
EMPTY = "∅"

OBSIDIAN_CONFIG_CANDIDATES = (
    Path(os.environ.get("APPDATA", "")) / "obsidian" / "obsidian.json" if os.environ.get("APPDATA") else None,
    Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json",
    Path.home() / ".config" / "obsidian" / "obsidian.json",
)


# ---------- 库定位 ----------

def registered_vault_root(book_root: Path) -> Path | None:
    """从书文件夹往上找含 .obsidian 的目录，且它登记在当前用户的 Obsidian 库清单里。"""
    vault = None
    for candidate in (book_root, *book_root.parents):
        if (candidate / ".obsidian").is_dir():
            vault = candidate
            break
    if vault is None:
        return None
    registry = None
    for path in OBSIDIAN_CONFIG_CANDIDATES:
        if path and path.is_file():
            registry = path
            break
    if registry is None:
        return None
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    wanted = os.path.normcase(str(vault.resolve()))
    for entry in (data.get("vaults") or {}).values():
        raw = entry.get("path") if isinstance(entry, dict) else None
        if not raw:
            continue
        try:
            if os.path.normcase(str(Path(raw).resolve())) == wanted:
                return vault
        except OSError:
            continue
    return None


class Location:
    """书在库里的位置：已登记的库 → vault 名 + 库内相对路径；否则省略 vault，路径写成 书文件夹/相对路径。"""

    def __init__(self, book_root: Path):
        self.book_root = book_root
        vault = registered_vault_root(book_root)
        if vault is not None:
            self.vault: str | None = vault.name
            self.prefix = book_root.resolve().relative_to(vault.resolve()).as_posix()
            self.inside = True
        else:
            self.vault = None
            self.prefix = book_root.name
            self.inside = False

    def library_path(self, relative: str) -> str:
        """书文件夹内的相对路径 → 写进 ![[...]] / 链接 file 参数的路径。"""
        clean = relative.replace("\\", "/").lstrip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean


def encode(value: object) -> str:
    return quote(str(value), safe="")


def suspect_uri(loc: Location, file: str, page: int, text: str, ctx: str) -> str:
    params = []
    if loc.vault:
        params.append(f"vault={encode(loc.vault)}")
    params.append(f"file={encode(loc.library_path(file))}")
    params.append(f"page={page}")
    params.append(f"text={encode(text)}")
    params.append(f"ctx={encode(ctx)}")
    return "obsidian://pdf-md-diff?" + "&".join(params)


# ---------- 旧清单解析（保留判定与截图） ----------

class OldBlock:
    def __init__(self, item_line: str, page: int | None):
        self.item_line = item_line
        self.page = page
        self.following: list[str] = []  # 条目下面缩进的行（截图等）
        found_id = ID_RE.search(item_line)
        self.id: str | None = found_id.group(1) if found_id else None
        checkbox = ITEM_RE.match(item_line)
        self.checked = bool(checkbox and checkbox.group(2) in "xX")


def parse_old(text: str) -> tuple[str, dict[str, OldBlock]]:
    """返回（第一个 ## 之前的前言，编号 → 块）。没有编号的旧条目不保留。"""
    lines = text.replace("\r\n", "\n").split("\n")
    first_heading = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
    preamble = "\n".join(lines[:first_heading]).rstrip()
    blocks: dict[str, OldBlock] = {}
    current: OldBlock | None = None
    page: int | None = None
    for line in lines[first_heading:]:
        heading = PAGE_HEADING_RE.match(line.strip())
        if heading:
            page = int(heading.group(1))
            current = None
            continue
        item = ITEM_RE.match(line)
        if item:
            current = OldBlock(line, page)
            if current.id:
                blocks[current.id] = current
            continue
        if line.startswith("#"):
            current = None
            continue
        if current is not None:
            if line.startswith((" ", "\t")):
                current.following.append(line)
            elif line.strip() == "":
                current = None
            else:
                current = None
    return preamble, blocks


def marks_of(raw: str) -> str:
    """现有行里的判定 / 存疑记号（去掉后拼回）。"""
    decided = DECIDED_RE.search(raw)
    doubt = DOUBT_RE.search(raw)
    return (decided.group(0) if decided else "") + (doubt.group(0) if doubt else "")


# ---------- 候选规整 ----------

def natural_key(text: str) -> list[object]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def normalize_readings(raw: object) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        for source, text in raw.items():
            out.append((str(source).strip(), "" if text is None else str(text)))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                out.append((str(item.get("source", "")).strip(), str(item.get("text") or "")))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]).strip(), str(item[1] or "")))
    return [(source, text) for source, text in out if source]


def display_parts(candidate: dict) -> tuple[str, str, str]:
    text = str(candidate.get("text") or "")
    before = candidate.get("before")
    after = candidate.get("after")
    if (before is None or after is None) and text:
        ctx = str(candidate.get("ctx") or "")
        at = ctx.find(text)
        if at != -1:
            before = ctx[:at] if before is None else before
            after = ctx[at + len(text):] if after is None else after
    if before is None:
        before = "" if text else str(candidate.get("ctx") or "")
    if after is None:
        after = ""
    return str(before), text, str(after)


def clean_rel(book_root: Path, file: str) -> str:
    value = str(file or "").replace("\\", "/").lstrip("/")
    prefix = book_root.name + "/"
    if value.startswith(prefix):
        value = value[len(prefix):]
    return value


def resolve_image(book_root: Path, candidate: dict, item_id: str) -> str | None:
    """返回相对书文件夹的图片路径；没有就 None。"""
    raw = candidate.get("image")
    if isinstance(raw, str) and raw.strip():
        path = raw.strip().replace("\\", "/")
        if "/" not in path:
            path = f"{NOTES_DIR}/{PICTURE_DIR}/{path}"
        return path if (book_root / path).is_file() else None
    default = f"{NOTES_DIR}/{PICTURE_DIR}/{item_id}.png"
    if (book_root / default).is_file():
        return default
    for ext in (".jpg", ".jpeg", ".webp"):
        alternate = f"{NOTES_DIR}/{PICTURE_DIR}/{item_id}{ext}"
        if (book_root / alternate).is_file():
            return alternate
    return None


def build_line(loc: Location, candidate: dict, item_id: str, checked: bool, marks: str) -> str:
    kind = str(candidate.get("kind") or "字").strip()
    before, text, after = display_parts(candidate)
    shown = text if text else EMPTY
    tail = f" · {kind} · {before}【{shown}】{after}"
    page = candidate.get("page")
    file = clean_rel(loc.book_root, str(candidate.get("file") or ""))
    if isinstance(page, int) and not isinstance(page, bool) and page > 0 and file:
        link = f"[PDF 第 {page} 页]({suspect_uri(loc, file, page, text, str(candidate.get('ctx') or ''))})"
    elif isinstance(page, int) and not isinstance(page, bool) and page > 0:
        link = f"PDF 第 {page} 页"
    else:
        link = "位置待定"
    readings = normalize_readings(candidate.get("readings"))
    if readings:
        tail += " ／ " + "；".join(f"{source} 作【{text or EMPTY}】" for source, text in readings)
    note = str(candidate.get("note") or "").strip().replace("\r", " ").replace("\n", " ")
    if note:
        tail += f"（{note}）"
    box = "x" if checked else " "
    return f"- [{box}] `{item_id}` {link}{tail}{marks}"


# ---------- 主流程 ----------

def load_candidates(path: str) -> list[dict]:
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, dict):
        items = data.get("candidates", [])
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("候选 JSON 应为数组或 {\"candidates\": [...]}")
    return [item for item in items if isinstance(item, dict)]


def next_ids(existing: dict[str, OldBlock], candidates: list[dict]) -> list[str]:
    used = set(existing)
    for item in candidates:
        if item.get("id"):
            used.add(str(item["id"]))
    highest = 0
    for value in used:
        match = re.fullmatch(r"C(\d+)", value)
        if match:
            highest = max(highest, int(match.group(1)))
    out: list[str] = []
    for item in candidates:
        if item.get("id"):
            out.append(str(item["id"]))
        else:
            highest += 1
            out.append(f"C{highest:05d}")
    return out


def render(book_root: Path, candidates: list[dict], old_text: str | None, title: str | None) -> str:
    loc = Location(book_root)
    book_title = title or book_root.name
    preamble = ""
    existing: dict[str, OldBlock] = {}
    if old_text:
        preamble, existing = parse_old(old_text)
    if not preamble.strip():
        preamble = f"---\ntype: 疑字清单\n---\n\n# {book_title} · 疑字清单"
    ids = next_ids(existing, candidates)

    # 页 → [(排序键, 文本块)]
    pages: dict[int | None, list[tuple[list[object], str]]] = {}
    listed_ids: set[str] = set()
    for candidate, item_id in zip(candidates, ids):
        listed_ids.add(item_id)
        old = existing.get(item_id)
        checked = bool(old and old.checked)
        marks = marks_of(old.item_line) if old else ""
        line = build_line(loc, candidate, item_id, checked, marks)
        image: str | None = None
        if old and old.following:
            for following in old.following:
                found = IMAGE_RE.search(following)
                if found:
                    image = found.group(1).strip()
                    break
        if image is None:
            relative = resolve_image(book_root, candidate, item_id)
            if relative:
                image = loc.library_path(relative)
        block = line + (f"\n  ![[{image}]]" if image else "")
        page = candidate.get("page")
        page_key = page if isinstance(page, int) and not isinstance(page, bool) and page > 0 else None
        pages.setdefault(page_key, []).append((natural_key(item_id), block))

    # 这次不再列出、但已勾或已有判定/存疑记号的旧条目：原样留下
    for item_id, old in existing.items():
        if item_id in listed_ids:
            continue
        has_mark = bool(DECIDED_RE.search(old.item_line) or DOUBT_RE.search(old.item_line))
        if old.checked or has_mark:
            block = "\n".join([old.item_line, *old.following]).rstrip()
            pages.setdefault(old.page, []).append((natural_key(item_id), block))

    ordered_pages = sorted((page for page in pages if page is not None)) + ([None] if None in pages else [])
    sections: list[str] = []
    for page in ordered_pages:
        heading = f"## PDF 第 {page} 页" if page is not None else "## 页码不明"
        blocks = [block for _, block in sorted(pages[page], key=lambda pair: pair[0])]
        sections.append(heading + "\n\n" + "\n\n".join(blocks))
    body = "\n\n".join(sections)
    return preamble.rstrip() + ("\n\n" + body if body else "") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 / 更新 <书名>_疑字清单.md")
    parser.add_argument("book_dir", help="书文件夹")
    parser.add_argument("--candidates", required=True, help="候选 JSON 文件；- 表示从标准输入读")
    parser.add_argument("--out", help="清单输出路径（默认 <书文件夹>/读书笔记/<书名>_疑字清单.md）")
    parser.add_argument("--title", help="书名（默认用书文件夹名）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要写入的内容，不落盘")
    args = parser.parse_args(argv)

    book_root = Path(args.book_dir).resolve()
    if not book_root.is_dir():
        print(f"找不到书文件夹：{book_root}", file=sys.stderr)
        return 1
    try:
        candidates = load_candidates(args.candidates)
    except (OSError, ValueError) as exc:
        print(f"读候选失败：{exc}", file=sys.stderr)
        return 1
    title = args.title or None
    if title is None:
        book_json = book_root / "attachments" / "book.json"
        if book_json.is_file():
            try:
                title = str(json.loads(book_json.read_text(encoding="utf-8")).get("title") or "") or None
            except (OSError, ValueError):
                title = None
    out_path = Path(args.out).resolve() if args.out else book_root / NOTES_DIR / f"{title or book_root.name}{LIST_SUFFIX}"
    old_text = out_path.read_text(encoding="utf-8") if out_path.is_file() else None
    rendered = render(book_root, candidates, old_text, title)

    if args.dry_run:
        sys.stdout.write(rendered)
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(rendered, encoding="utf-8")
    os.replace(tmp, out_path)
    count = len(candidates)
    print(f"已写入 {out_path}（本次列出 {count} 条，来自候选 JSON；已保留旧判定与截图）")
    return 0


if __name__ == "__main__":
    sys.exit(main())