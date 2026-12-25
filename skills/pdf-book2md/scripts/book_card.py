#!/usr/bin/env python3
"""书籍卡 frontmatter：读取外部模板、解析元数据、生成 YAML 字段。

模板路径从环境变量 `PDF_BOOK2MD_TEMPLATE` 或仓库根目录 `.env.local` 读取；
`.env.local` 不提交到公开仓库。模板无法读取时直接报错，不做静默兜底。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL_ROOT = Path(__file__).resolve().parents[1]
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|$)", re.S)
FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
DOC_ID_RE = re.compile(r"^doc_id\s*:\s*[\"']?([A-Za-z]+-\d+)[\"']?\s*$", re.M)
PLACEHOLDER_RE = re.compile(r"<%.*?%>")

REQUIRED_FIELDS = {"title", "pdf", "doc_id", "doc_type", "author", "publisher",
                   "published_date", "edition", "created", "updated", "summary", "tags"}


class BookCardError(RuntimeError):
    """模板或书籍卡配置错误。"""


def load_local_env() -> dict[str, str]:
    """读取本机配置；真实环境变量优先于 .env.local。"""
    env = dict(os.environ)
    for path in (SKILL_ROOT / ".env.local", REPO_ROOT / ".env.local"):
        if not path.exists():
            continue
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            env.setdefault(key, value)
    return env


def resolve_template_path(cli_path: str | None = None) -> Path:
    """按 --template > 环境变量 > .env.local 的顺序确定模板路径。"""
    env = load_local_env()
    raw = cli_path or env.get("PDF_BOOK2MD_TEMPLATE", "").strip()
    if not raw:
        raise BookCardError(
            "无法获取书籍模板：未配置 PDF_BOOK2MD_TEMPLATE。\n"
            f"请在 {REPO_ROOT / '.env.local'} 中写入模板路径，或在命令中传入 --template <模板路径>。\n"
            "请先确认模板位置后再继续；本次转换已停止。"
        )
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (REPO_ROOT / path).resolve()
    if not path.exists() or not path.is_file():
        raise BookCardError(
            f"无法获取书籍模板：文件不存在：{path}\n"
            "请检查 .env.local 中的 PDF_BOOK2MD_TEMPLATE，或使用 --template 指定正确路径。\n"
            "请用户决定如何处理；本次转换已停止。"
        )
    return path


def resolve_vault_path(cli_path: str | None = None) -> Path | None:
    env = load_local_env()
    raw = cli_path or env.get("PDF_BOOK2MD_VAULT", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (REPO_ROOT / path).resolve()
    return path.resolve()


def split_frontmatter(text: str) -> tuple[str | None, str]:
    """拆出 frontmatter 文本和正文，正文保持原样。"""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text
    return match.group(1), text[match.end():]


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value[1:-1]
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1]
    return value


def parse_frontmatter_fields(fm_text: str) -> list[dict[str, Any]]:
    """按出现顺序解析顶层字段，支持简单标量和 `tags:` 列表。"""
    fields: list[dict[str, Any]] = []
    for raw in fm_text.splitlines():
        if not raw.strip():
            continue
        if raw[:1] in (" ", "\t", "-") and fields:
            stripped = raw.strip()
            if stripped.startswith("-"):
                item = _unquote(stripped[1:].strip())
                fields[-1]["items"].append(item)
            continue
        match = FIELD_RE.match(raw)
        if not match:
            continue
        key, rest = match.group(1), match.group(2).strip()
        entry: dict[str, Any] = {"key": key, "raw": rest, "items": [], "value": ""}
        if rest.startswith("[") and rest.endswith("]"):
            inner = rest[1:-1].strip()
            entry["value"] = [] if not inner else [_unquote(part) for part in inner.split(",")]
        elif rest == "":
            entry["value"] = ""
        else:
            entry["value"] = _unquote(rest)
        fields.append(entry)
    for entry in fields:
        if entry["items"] and entry["value"] in ("", []):
            entry["value"] = list(entry["items"])
    return fields


def parse_frontmatter_text(text: str) -> tuple[list[dict[str, Any]], str]:
    fm_text, body = split_frontmatter(text)
    return (parse_frontmatter_fields(fm_text) if fm_text is not None else []), body


def read_frontmatter(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    fields, _ = parse_frontmatter_text(text)
    return {field["key"]: field["value"] for field in fields}


def load_template(cli_path: str | None = None) -> tuple[Path, list[dict[str, Any]]]:
    """读取并校验模板 frontmatter。返回（路径，字段定义）。"""
    path = resolve_template_path(cli_path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise BookCardError(
            f"无法读取书籍模板：{path}（{exc}）\n"
            "请用户决定：修复模板文件后重试，或用 --template 指定另一份模板。"
        ) from exc
    fm_text, _ = split_frontmatter(text)
    if fm_text is None:
        raise BookCardError(f"书籍模板缺少 YAML frontmatter：{path}\n请用户确认模板内容；本次转换已停止。")
    fields = parse_frontmatter_fields(fm_text)
    if not fields:
        raise BookCardError(f"书籍模板 frontmatter 为空：{path}\n请用户确认模板内容；本次转换已停止。")
    keys = [field["key"] for field in fields]
    missing = sorted(REQUIRED_FIELDS - set(keys))
    if missing:
        raise BookCardError(
            f"书籍模板缺少字段：{'、'.join(missing)}（模板：{path}）\n"
            "请用户确认模板是否完整；本次转换已停止。"
        )
    return path, fields


def _yaml_scalar(value: Any) -> str:
    text = str(value)
    if text == "":
        return '""'
    if "\n" in text or "\r" in text or ": " in text or " #" in text or text != text.strip():
        return json.dumps(text, ensure_ascii=False)
    if text[0] in "-?:,[]{}#&*!|>'\"%@`":
        return json.dumps(text, ensure_ascii=False)
    return text


def _resolve_default(field: dict[str, Any], book_title: str, now: str) -> Any:
    raw = field["raw"]
    if not raw:
        return ""
    value = raw
    value = value.replace("<% tp.file.folder() %>", book_title)
    value = value.replace("<% tp.file.title() %>", book_title)
    value = re.sub(
        r'<% tp\.file\.creation_date\(["\']YYYY-MM-DDTHH:MM["\']\) %>',
        now,
        value,
    )
    if PLACEHOLDER_RE.search(value):
        raise BookCardError(
            f"书籍模板字段 {field['key']} 含有无法解析的 Templater 占位符：{raw}\n"
            "请用户决定如何填写该字段；本次转换已停止。"
        )
    if value.strip() == "[]" or value.strip() == "{}":
        return [] if value.strip() == "[]" else {}
    return _unquote(value)


def render_frontmatter(
    template_fields: list[dict[str, Any]],
    values: dict[str, Any],
    book_title: str,
    now: str,
) -> str:
    """按模板字段顺序渲染 YAML frontmatter。"""
    lines = ["---"]
    for field in template_fields:
        key = field["key"]
        if key in values and values[key] is not None:
            value = values[key]
        else:
            value = _resolve_default(field, book_title, now)
        if isinstance(value, list):
            if not value:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in value:
                    lines.append(f"  - {_yaml_scalar(item)}")
        elif isinstance(value, dict):
            lines.append(f"{key}: {{}}")
        elif value == "":
            if field["raw"] == "":
                lines.append(f"{key}:")
            elif field["raw"] == '""':
                lines.append(f'{key}: ""')
            else:
                lines.append(f"{key}: {field['raw'] or '""'}")
        else:
            if key in {"pdf", "summary"}:
                rendered = json.dumps(str(value), ensure_ascii=False)
            else:
                rendered = _yaml_scalar(value)
            lines.append(f"{key}: {rendered}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def render_book_markdown(
    template_fields: list[dict[str, Any]],
    values: dict[str, Any],
    body: str,
    book_title: str,
    now: str,
) -> str:
    fm = render_frontmatter(template_fields, values, book_title, now)
    return fm + (body if body.startswith("\n") or body == "" else "\n" + body)


def extract_pdf_metadata(pdf: Path) -> dict[str, str]:
    """只取 PDF 自带的可靠字段；不把创建日期等容易误读的值当出版信息。"""
    try:
        import pymupdf  # type: ignore
        with pymupdf.open(str(pdf)) as doc:
            meta = doc.metadata or {}
    except Exception:
        return {}
    out: dict[str, str] = {}
    author = (meta.get("author") or "").strip()
    if author:
        out["author"] = author
    return out


def find_metadata_markdown(pdf: Path, out: Path, title: str) -> list[Path]:
    candidates = [
        pdf.with_suffix(".md"),
        pdf.parent / f"{title}.md",
        out / f"{title}.md",
    ]
    seen: set[Path] = set()
    found: list[Path] = []
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in seen and path.is_file():
            seen.add(resolved)
            found.append(path)
    return found


def load_metadata_json(path: str | Path | None) -> dict[str, Any]:
    if not path:
        return {}
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = (REPO_ROOT / p).resolve()
    if not p.is_file():
        raise BookCardError(f"找不到元数据文件：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise BookCardError(f"元数据文件不是合法 JSON：{p}（{exc}）") from exc
    if not isinstance(data, dict):
        raise BookCardError(f"元数据文件顶层必须是对象：{p}")
    return data


def load_tag_vocab(vault: Path | None) -> dict[str, str]:
    """返回 规范标签/别名 -> 规范标签 的映射；读不到返回空映射。"""
    if not vault:
        return {}
    path = vault / "标签词表.md"
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8-sig", errors="ignore")
    mapping: dict[str, str] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        match_tag = re.match(r"^-\s+tag:\s*(.+?)\s*$", line)
        if match_tag:
            current = _unquote(match_tag.group(1)).lstrip("#").strip()
            if current:
                mapping[current] = current
            continue
        match_alias = re.match(r"^aliases:\s*\[(.*)\]\s*$", line)
        if match_alias and current:
            inner = match_alias.group(1).strip()
            if inner:
                for alias in inner.split(","):
                    alias = _unquote(alias).lstrip("#").strip()
                    if alias:
                        mapping[alias] = current
    return mapping


def normalize_tags(raw_tags: Any, vocab: dict[str, str]) -> tuple[list[str], list[str]]:
    warnings: list[str] = []
    if raw_tags is None:
        raw_tags = []
    if isinstance(raw_tags, str):
        raw_tags = [part.strip() for part in raw_tags.split(",") if part.strip()]
    if not isinstance(raw_tags, list):
        raw_tags = []
    result: list[str] = []
    for raw in raw_tags:
        tag = str(raw).strip().lstrip("#").strip()
        if not tag:
            continue
        canonical = vocab.get(tag) if vocab else tag
        if not canonical:
            warnings.append(f"标签不在词表中，已忽略：{tag}")
            continue
        if canonical not in result:
            result.append(canonical)
    return result, warnings


def collect_book_metadata(
    pdf: Path,
    out: Path,
    title: str,
    overrides: dict[str, Any],
    vocab: dict[str, str],
) -> tuple[dict[str, Any], list[str], list[str]]:
    """字段优先级：同目录同名 md > PDF 元数据 > 外部 metadata JSON。"""
    values: dict[str, Any] = {
        "author": "", "publisher": "", "published_date": "", "edition": "",
        "summary": "", "tags": [],
    }
    sources: list[str] = []
    warnings: list[str] = []
    for md_path in find_metadata_markdown(pdf, out, title):
        fm = read_frontmatter(md_path)
        if fm:
            sources.append(str(md_path))
        for key in ("author", "publisher", "published_date", "edition", "summary"):
            if not values[key] and fm.get(key):
                values[key] = fm[key]
        if not values["tags"] and fm.get("tags"):
            values["tags"] = fm["tags"]
    pdf_meta = extract_pdf_metadata(pdf)
    for key, val in pdf_meta.items():
        if key in values and not values[key]:
            values[key] = val
            sources.append("PDF 元数据")
    for key in ("author", "publisher", "published_date", "edition", "summary"):
        if not values[key] and overrides.get(key):
            values[key] = overrides[key]
    if not values["tags"] and overrides.get("tags"):
        values["tags"] = overrides["tags"]
    canonical_tags, tag_warnings = normalize_tags(values["tags"], vocab)
    warnings.extend(tag_warnings)
    values["tags"] = canonical_tags
    for key in ("author", "publisher", "published_date", "edition", "summary"):
        if not values[key]:
            warnings.append(f"未找到书籍元数据字段：{key}")
    if not values["tags"]:
        warnings.append("书籍标签为空（无匹配的规范标签）")
    return values, sources, warnings


def extractive_summary(body: str, max_len: int = 120) -> str:
    """从正文提取首个有效段落作为摘要，不编造内容。"""
    text = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    candidates: list[str] = []
    short_candidates: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("|"):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"[*_`>]", "", line).strip()
        if re.match(r"^第[一二三四五六七八九十百\d]+部分", line) and len(line) < 60:
            continue
        if len(re.findall(r"[\u4e00-\u9fff]", line)) < 8:
            continue
        if len(line) >= 25:
            candidates.append(line)
        elif len(line) >= 12:
            short_candidates.append(line)
    if not candidates:
        candidates = short_candidates
    if not candidates:
        return ""
    first = candidates[0]
    pieces: list[str] = []
    for sentence in re.split(r"(?<=[。！？!?；;])", first):
        if not sentence:
            continue
        if sum(len(p) for p in pieces) + len(sentence) > max_len and pieces:
            break
        pieces.append(sentence)
        if sum(len(p) for p in pieces) >= 40:
            break
    summary = "".join(pieces).strip()
    if len(summary) > max_len:
        summary = summary[:max_len].rstrip() + "…"
    return summary


def format_timestamp(dt: datetime | None = None) -> str:
    return (dt or datetime.now()).strftime("%Y-%m-%dT%H:%M")


def iter_markdown_files(root: Path):
    skip = {".git", ".obsidian", "node_modules", "__pycache__", "attachments"}
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            if name.lower().endswith(".md"):
                yield Path(dirpath) / name


def collect_doc_ids(roots: list[Path]) -> dict[str, list[Path]]:
    mapping: dict[str, list[Path]] = {}
    for root in roots:
        if not root:
            continue
        for path in iter_markdown_files(root):
            try:
                with path.open("r", encoding="utf-8-sig", errors="ignore") as handle:
                    head = handle.read(8192)
            except OSError:
                continue
            match = DOC_ID_RE.search(head)
            if match:
                mapping.setdefault(match.group(1), []).append(path)
    return mapping


def parse_doc_id_start(value: str, prefix: str = "book") -> int:
    match = re.match(rf"^{re.escape(prefix)}-(\d+)$", value.strip())
    if not match:
        raise BookCardError(f"--doc-id-start 格式应为 {prefix}-0001，实际：{value}")
    return int(match.group(1))


def next_doc_id(prefix: str, number: int) -> str:
    return f"{prefix}-{number:04d}"