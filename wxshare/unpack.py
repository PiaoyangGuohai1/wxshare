"""Safe ZIP & single-item unpacker and deterministic WeChat content parser (stdlib only, zero network)."""

from __future__ import annotations

import html
import json
import os
import plistlib
import re
import secrets
import shutil
import stat
import time
import urllib.parse
import zipfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from wxshare.config import (
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_BYTES,
    DEFAULT_PREVIEW_MAX_CHARS,
    default_state_dir,
)

TRANSCRIPT_EXTENSIONS = {".txt", ".md", ".html", ".htm", ".xml", ".json"}
LINK_SHORTCUT_EXTENSIONS = {".url", ".webloc"}
RESERVED_META_FILES = {
    "_summary.json",
    "_handoff.md",
    "_launch_spec.json",
    "_launch_terminal.command",
    "_command_output.txt",
}
RESERVED_INTERNAL_DIRS = {"_source"}

_STAGING_PREFIX_RE = re.compile(r"^([A-Za-z0-9_-]{1,32}?)-[0-9a-fA-F]{4,32}(?:txt)?__(.+)$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_BUNDLE_PREFIX_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DURATION_SPEC_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([dhDH])\s*$")

_XIAOHONGSHU_ROOT_DOMAINS = (
    "xiaohongshu.com",
    "xhslink.com",
    "xhslink.cn",
    "rednote.com",
)

# Stop URL matching before whitespace, HTML quotes/brackets, or CJK fullwidth punctuation.
_URL_RE = re.compile(
    r"""https?://[^\s<>"'`\x00-\x1f\uff0c\u3002\uff1b\uff01\uff1f\u3001\u201d\u2019\u3011\uff09\u300b]+""",
    re.IGNORECASE,
)
_TRAILING_URL_PUNCT = ".,;:!?)]}'\"\\>"

_IGNORED_URL_HOSTS = {
    "www.w3.org",
    "w3.org",
    "schemas.openxmlformats.org",
    "schemas.microsoft.com",
    "ns.adobe.com",
    "purl.org",
}

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:br|p|div|li|tr|h[1-6]|blockquote|section|article|header|footer|msg|item|recorditem|title|des)\b[^>]*>",
    re.IGNORECASE,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


class UnpackSecurityError(ValueError):
    """Raised when an input archive violates Zip Slip, symlink, count, or size security guards."""


def default_inbox_root(home: Path | None = None) -> Path:
    return default_state_dir(home) / "inbox"


def format_human_size(num_bytes: int) -> str:
    """Format byte count into human-readable string (`B`, `KB`, `MB`, `GB`)."""
    size = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def legacy_staging_bot(inputs: Sequence[str], extension_ids: Sequence[str]) -> str | None:
    """Use only the outer staging names and exact sandbox IDs, never payload content."""
    hints: set[str | None] = set()
    for raw in inputs:
        path = Path(raw)
        match = _STAGING_PREFIX_RE.match(path.name)
        slug = match[1].lower() if match else None
        if path.parent.match("Library/Containers/*/Data/tmp"):
            container = path.parents[2].name
            if container in extension_ids:
                container_slug = container.rsplit(".", 1)[1]
                if slug and slug != container_slug:
                    raise ValueError("Staging filename and Share Extension container disagree")
                slug = container_slug
            elif slug and slug != "wxshare" and (extension_ids or container.endswith("." + slug)):
                raise ValueError("Unrecognized legacy Share Extension container")
        hints.add(slug if extension_ids and slug != "wxshare" else None)
    if len(hints) > 1:
        raise ValueError("Conflicting Share Extension targets")
    return next(iter(hints), None)


def strip_staging_prefix(filename: str) -> str:
    """Remove `.appex` staging prefix (`wxshare-<id>__<name>`) and sanitize basename."""
    base = filename.replace("\\", "/").split("/")[-1].replace("\x00", "").strip()
    m = _STAGING_PREFIX_RE.match(base)
    if m and m[2].strip():
        base = m[2].strip()
    if not base or base in {".", ".."}:
        return "shared_item"
    return base


def _ensure_dir_0700(path: Path) -> None:
    if path.is_symlink():
        raise UnpackSecurityError(f"Refusing to use symlinked directory: {path}")
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _open_write_0600(dest: Path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(dest), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        os.close(fd)
        raise
    return os.fdopen(fd, "wb")


def _write_bytes_0600(dest: Path, data: bytes) -> None:
    with _open_write_0600(dest) as fh:
        fh.write(data)


def _decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Decode ZIP entry filename handling both UTF-8 flag bit 11 and legacy UTF-8/GB18030 byte names."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return name


def _validate_rel_parts(raw_name: str, inbox_dir: Path) -> list[str]:
    """Validate a ZIP member path against null bytes, drive prefixes, absolute paths, and `..` traversal."""
    if "\x00" in raw_name:
        raise UnpackSecurityError("Null byte rejected in ZIP entry filename")
    if raw_name.startswith(("/", "\\")):
        raise UnpackSecurityError(f"Absolute path rejected in ZIP archive: {raw_name!r}")
    if _DRIVE_PREFIX_RE.match(raw_name):
        raise UnpackSecurityError(f"Drive-prefixed path rejected in ZIP archive: {raw_name!r}")

    normalized = raw_name.replace("\\", "/")
    raw_parts = [seg for seg in normalized.split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in raw_parts):
        raise UnpackSecurityError(f"Path traversal ('..') rejected in ZIP archive: {raw_name!r}")
    if not raw_parts:
        return []

    candidate = (inbox_dir / Path(*raw_parts)).resolve()
    root_resolved = inbox_dir.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise UnpackSecurityError(f"Resolved path escapes target directory: {raw_name!r}")
    return raw_parts


def _is_macos_metadata_junk(parts: list[str]) -> bool:
    if not parts:
        return True
    if parts[0] == "__MACOSX":
        return True
    leaf = parts[-1]
    return leaf == ".DS_Store" or leaf.startswith("._")


def _unique_dest_path(base_dir: Path, rel_parts: list[str]) -> Path:
    parts = list(rel_parts)
    if len(parts) == 1 and parts[0] in RESERVED_META_FILES:
        parts[0] = f"payload_{parts[0]}"
    dest = base_dir / Path(*parts)
    if not dest.exists():
        return dest
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    counter = 2
    while True:
        alt = parent / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


def _extract_zip_safely(
    zip_path: Path,
    inbox_dir: Path,
    *,
    max_total_bytes: int,
    max_files: int,
) -> None:
    if not zipfile.is_zipfile(zip_path):
        raise ValueError(f"Invalid or corrupted ZIP archive: {zip_path}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files * 3 + 50:
            raise UnpackSecurityError(
                f"ZIP entry count ({len(infos)}) exceeds safety limit (max_files={max_files})"
            )

        planned: list[tuple[zipfile.ZipInfo, list[str]]] = []
        declared_total = 0
        file_count = 0

        for info in infos:
            decoded_name = _decode_zip_filename(info)
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(unix_mode):
                raise UnpackSecurityError(f"Symlink rejected in ZIP archive: {decoded_name!r}")
            if unix_mode != 0:
                ftype = stat.S_IFMT(unix_mode)
                if ftype not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise UnpackSecurityError(f"Special file mode rejected in ZIP archive: {decoded_name!r}")

            parts = _validate_rel_parts(decoded_name, inbox_dir)
            is_dir = info.is_dir() or decoded_name.endswith(("/", "\\")) or stat.S_ISDIR(unix_mode)
            if is_dir:
                continue

            file_count += 1
            if file_count > max_files:
                raise UnpackSecurityError(
                    f"ZIP file count exceeds cap ({file_count} > {max_files})"
                )
            if info.file_size < 0:
                raise UnpackSecurityError(f"Negative file size in ZIP header: {decoded_name!r}")
            declared_total += info.file_size
            if declared_total > max_total_bytes:
                raise UnpackSecurityError(
                    f"ZIP declared uncompressed size ({declared_total} bytes) exceeds cap ({max_total_bytes} bytes)"
                )

            if _is_macos_metadata_junk(parts):
                continue
            planned.append((info, parts))

        actual_total = 0
        root_resolved = inbox_dir.resolve()
        for info, parts in planned:
            dest = _unique_dest_path(inbox_dir, parts)
            cur = inbox_dir
            for folder in dest.relative_to(inbox_dir).parts[:-1]:
                cur = cur / folder
                if cur.is_symlink():
                    raise UnpackSecurityError(f"Refusing to traverse symlink directory: {cur}")
                _ensure_dir_0700(cur)

            resolved_dest = dest.resolve()
            if root_resolved not in resolved_dest.parents:
                raise UnpackSecurityError(f"Resolved extraction path escaped inbox_dir: {dest}")

            try:
                with zf.open(info, "r") as src_fh, _open_write_0600(dest) as dst_fh:
                    while True:
                        chunk = src_fh.read(65536)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_total_bytes:
                            raise UnpackSecurityError(
                                f"ZIP uncompressed stream exceeded cap ({actual_total} > {max_total_bytes} bytes)"
                            )
                        dst_fh.write(chunk)
            except zipfile.BadZipFile as exc:
                raise UnpackSecurityError(f"Corrupted or tampered ZIP stream rejected: {exc}") from exc


def _copy_single_inputs_safely(
    input_paths: Sequence[Path],
    inbox_dir: Path,
    *,
    max_total_bytes: int,
    max_files: int,
) -> None:
    if len(input_paths) > max_files:
        raise UnpackSecurityError(f"Input file count ({len(input_paths)}) exceeds cap ({max_files})")

    total_bytes = 0
    for src in input_paths:
        st = src.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise UnpackSecurityError(f"Symlink input rejected: {src}")
        if not stat.S_ISREG(st.st_mode):
            raise UnpackSecurityError(f"Non-regular file input rejected: {src}")
        total_bytes += st.st_size
        if total_bytes > max_total_bytes:
            raise UnpackSecurityError(
                f"Input size ({total_bytes} bytes) exceeds cap ({max_total_bytes} bytes)"
            )

        clean_name = strip_staging_prefix(src.name)
        dest = _unique_dest_path(inbox_dir, [clean_name])
        written = 0
        with src.open("rb") as src_fh, _open_write_0600(dest) as dst_fh:
            while True:
                chunk = src_fh.read(65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_total_bytes:
                    raise UnpackSecurityError(f"Input stream exceeded cap ({max_total_bytes} bytes)")
                dst_fh.write(chunk)


def decode_text_with_fallback(raw: bytes) -> str | None:
    """Decode bytes using UTF-8-SIG -> UTF-16 BOM -> GB18030 -> UTF-8 replace; return None if binary."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if b"\x00" in raw[:8192]:
        return None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _clean_url_token(token: str) -> str:
    cleaned = html.unescape(token).strip()
    while cleaned and cleaned[-1] in _TRAILING_URL_PUNCT:
        if cleaned[-1] == ")" and cleaned.count("(") >= cleaned.count(")"):
            break
        cleaned = cleaned[:-1]
    return cleaned


def _is_xiaohongshu_host(host: str) -> bool:
    cleaned = (host or "").lower().strip(".")
    return any(
        cleaned == dom or cleaned.endswith(f".{dom}")
        for dom in _XIAOHONGSHU_ROOT_DOMAINS
    )


def classify_urls_from_text(text: str) -> tuple[list[str], list[str], list[str]]:
    """Return `(wechat_article_urls, xiaohongshu_urls, other_urls)` deduplicated in first-seen order."""
    unescaped = html.unescape(text)
    candidates: list[str] = []
    for match in _URL_RE.finditer(unescaped):
        url = _clean_url_token(match.group(0))
        if url:
            candidates.append(url)

    wechat_urls: list[str] = []
    xiaohongshu_urls: list[str] = []
    other_urls: list[str] = []
    seen_wechat: set[str] = set()
    seen_xhs: set[str] = set()
    seen_other: set[str] = set()

    for url in candidates:
        try:
            parsed = urllib.parse.urlsplit(url)
        except ValueError:
            continue
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if scheme not in ("http", "https") or not host or "." not in host:
            continue
        if host in _IGNORED_URL_HOSTS:
            continue

        if host == "mp.weixin.qq.com":
            frag = parsed.fragment.lower()
            norm_frag = "" if frag in ("", "rd", "wechat_redirect") else parsed.fragment
            dedup_key = urllib.parse.urlunsplit((scheme, host, parsed.path, parsed.query, norm_frag))
            if dedup_key not in seen_wechat:
                seen_wechat.add(dedup_key)
                wechat_urls.append(url)
        elif _is_xiaohongshu_host(host):
            dedup_key = urllib.parse.urlunsplit((scheme, host, parsed.path, parsed.query, parsed.fragment))
            if dedup_key not in seen_xhs:
                seen_xhs.add(dedup_key)
                xiaohongshu_urls.append(url)
        else:
            if url not in seen_other:
                seen_other.add(url)
                other_urls.append(url)

    return wechat_urls, xiaohongshu_urls, other_urls


def extract_urls_from_text(text: str) -> tuple[list[str], list[str]]:
    """Return `(wechat_article_urls, other_urls)` deduplicated in first-seen order."""
    wechat_urls, xiaohongshu_urls, other_urls = classify_urls_from_text(text)
    return wechat_urls, [*xiaohongshu_urls, *other_urls]


def _collect_json_strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_json_strings(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_json_strings(item, out)


def _html_or_xml_to_readable_text(raw_text: str) -> str:
    without_scripts = _SCRIPT_STYLE_RE.sub("", raw_text)
    with_breaks = _BLOCK_TAG_RE.sub("\n", without_scripts)
    stripped = _ANY_TAG_RE.sub("", with_breaks)
    unescaped = html.unescape(stripped)
    lines = [ln.strip() for ln in unescaped.splitlines()]
    compact: list[str] = []
    blank_run = 0
    for ln in lines:
        if not ln:
            blank_run += 1
            if blank_run <= 1 and compact:
                compact.append("")
        else:
            blank_run = 0
            compact.append(ln)
    return "\n".join(compact).strip()


def _parse_link_shortcut(path: Path, raw: bytes) -> tuple[str, list[str]]:
    """Parse `.url` or `.webloc` file into `(readable_text, discovered_urls)`."""
    ext = path.suffix.lower()
    if ext == ".webloc":
        try:
            pl = plistlib.loads(raw)
            if isinstance(pl, dict) and isinstance(pl.get("URL"), str):
                url = pl["URL"].strip()
                title = str(pl.get("Title") or "").strip()
                lines = [f"Title: {title}" if title else "", f"URL: {url}"]
                return "\n".join(x for x in lines if x), [url]
        except Exception:
            pass

    decoded = decode_text_with_fallback(raw) or ""
    urls: list[str] = []
    title = ""
    for line in decoded.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("URL="):
            u = stripped[4:].strip()
            if u:
                urls.append(u)
        elif stripped.upper().startswith("TITLE="):
            title = stripped[6:].strip()
    if urls:
        lines = [f"Title: {title}" if title else "", *(f"URL: {u}" for u in urls)]
        return "\n".join(x for x in lines if x), urls
    return decoded.strip(), []


def _derive_title(
    *,
    source_hint: str,
    transcript_blocks: list[tuple[str, str]],
    wechat_urls: list[str],
    xiaohongshu_urls: list[str] = (),
    other_urls: list[str],
    attachments: list[dict[str, Any]],
) -> str:
    cleaned_hint = strip_staging_prefix(source_hint)
    stem = Path(cleaned_hint).stem if cleaned_hint else ""
    generic_stems = {
        "",
        "shared",
        "shared_item",
        "shared_link",
        "shared_text",
        "shared_file",
        "shared_attachment",
        "wechat-chat-history",
        "聊天记录",
        "chat",
        "archive",
        "index",
        "message",
    }
    if stem and stem.lower() not in generic_stems:
        return stem[:80]

    for _, text in transcript_blocks:
        for line in text.splitlines():
            s = line.strip().lstrip("#").strip()
            if not s:
                continue
            if s.lower().startswith("title:"):
                s = s[6:].strip()
            if s and not s.startswith(("http://", "https://", "[InternetShortcut]")):
                return s[:80]

    if wechat_urls:
        return f"WeChat Articles ({len(wechat_urls)})"
    if xiaohongshu_urls:
        return f"Xiaohongshu Notes ({len(xiaohongshu_urls)})"
    if other_urls:
        return f"Shared Links ({len(other_urls)})"
    if attachments:
        first_name = Path(attachments[0]["rel_path"]).name
        if len(attachments) == 1:
            return first_name[:80]
        return f"{first_name} (+{len(attachments) - 1} files)"[:80]
    return "Shared WeChat Content"


def scan_inbox_dir(
    inbox_dir: Path,
    *,
    source_hint: str = "",
    target_bot: str | None = None,
    preview_max_chars: int = DEFAULT_PREVIEW_MAX_CHARS,
) -> dict[str, Any]:
    """Scan an unpacked `inbox_dir` deterministically and persist `_summary.json`."""
    resolved_dir = inbox_dir.expanduser().resolve()
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Inbox directory does not exist: {resolved_dir}")

    transcript_files: list[str] = []
    transcript_abs_paths: list[str] = []
    transcript_blocks: list[tuple[str, str]] = []
    total_lines = 0

    all_wechat_urls: list[str] = []
    all_xiaohongshu_urls: list[str] = []
    all_other_urls: list[str] = []
    seen_wx: set[str] = set()
    seen_xhs: set[str] = set()
    seen_other: set[str] = set()

    attachments: list[dict[str, Any]] = []

    def _merge_urls(wx_list: list[str], xhs_list: list[str], other_list: list[str]) -> None:
        for u in wx_list:
            wx_norm, _, _ = classify_urls_from_text(u)
            key = wx_norm[0] if wx_norm else u
            parsed = urllib.parse.urlsplit(key)
            frag = parsed.fragment.lower()
            norm_frag = "" if frag in ("", "rd", "wechat_redirect") else parsed.fragment
            dkey = urllib.parse.urlunsplit(
                (parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.path, parsed.query, norm_frag)
            )
            if dkey not in seen_wx:
                seen_wx.add(dkey)
                all_wechat_urls.append(key)
        for u in xhs_list:
            _, xhs_norm, _ = classify_urls_from_text(u)
            key = xhs_norm[0] if xhs_norm else u
            parsed = urllib.parse.urlsplit(key)
            dkey = urllib.parse.urlunsplit(
                (
                    parsed.scheme.lower(),
                    (parsed.hostname or "").lower(),
                    parsed.path,
                    parsed.query,
                    parsed.fragment,
                )
            )
            if dkey not in seen_xhs:
                seen_xhs.add(dkey)
                all_xiaohongshu_urls.append(key)
        for u in other_list:
            if u not in seen_other:
                seen_other.add(u)
                all_other_urls.append(u)

    all_files = sorted(
        (
            p
            for p in resolved_dir.rglob("*")
            if p.is_file()
            and not p.is_symlink()
            and p.name not in RESERVED_META_FILES
            and p.name != ".DS_Store"
            and p.relative_to(resolved_dir).parts[0] not in RESERVED_INTERNAL_DIRS
        ),
        key=lambda p: (len(p.relative_to(resolved_dir).parts), p.relative_to(resolved_dir).as_posix()),
    )

    for fpath in all_files:
        rel = fpath.relative_to(resolved_dir).as_posix()
        ext = fpath.suffix.lower()
        size_bytes = fpath.stat().st_size

        if ext in LINK_SHORTCUT_EXTENSIONS:
            raw = fpath.read_bytes()
            readable, direct_urls = _parse_link_shortcut(fpath, raw)
            for du in direct_urls:
                wx_u, xhs_u, oth_u = classify_urls_from_text(du)
                _merge_urls(wx_u, xhs_u, oth_u)
            wx_u, xhs_u, oth_u = classify_urls_from_text(readable)
            _merge_urls(wx_u, xhs_u, oth_u)
            if readable:
                transcript_files.append(rel)
                transcript_abs_paths.append(str(fpath))
                lines = [ln for ln in readable.splitlines() if ln.strip()]
                total_lines += len(lines)
                transcript_blocks.append((rel, readable))
            continue

        if ext in TRANSCRIPT_EXTENSIONS:
            raw = fpath.read_bytes()
            decoded = decode_text_with_fallback(raw)
            if decoded is not None:
                wx_u, xhs_u, oth_u = classify_urls_from_text(decoded)
                _merge_urls(wx_u, xhs_u, oth_u)

                readable = decoded.strip()
                if ext == ".json":
                    try:
                        parsed_json = json.loads(decoded)
                        json_strings: list[str] = []
                        _collect_json_strings(parsed_json, json_strings)
                        joined_json_str = "\n".join(json_strings)
                        j_wx, j_xhs, j_oth = classify_urls_from_text(joined_json_str)
                        _merge_urls(j_wx, j_xhs, j_oth)
                        readable = json.dumps(parsed_json, ensure_ascii=False, indent=2)
                    except json.JSONDecodeError:
                        pass
                elif ext in (".html", ".htm", ".xml"):
                    readable = _html_or_xml_to_readable_text(decoded)

                transcript_files.append(rel)
                transcript_abs_paths.append(str(fpath))
                line_count = len([ln for ln in readable.splitlines() if ln.strip()])
                total_lines += line_count
                if readable:
                    transcript_blocks.append((rel, readable))
                continue

        attachments.append(
            {
                "rel_path": rel,
                "abs_path": str(fpath),
                "size_bytes": size_bytes,
                "size_human": format_human_size(size_bytes),
            }
        )

    if len(transcript_blocks) == 1:
        combined_transcript = transcript_blocks[0][1]
    else:
        combined_transcript = "\n\n".join(
            f"=== {rel} ===\n{body}" for rel, body in transcript_blocks
        )

    full_char_count = len(combined_transcript)
    truncated = full_char_count > preview_max_chars
    preview_text = combined_transcript[:preview_max_chars] if truncated else combined_transcript

    title = _derive_title(
        source_hint=source_hint,
        transcript_blocks=transcript_blocks,
        wechat_urls=all_wechat_urls,
        xiaohongshu_urls=all_xiaohongshu_urls,
        other_urls=all_other_urls,
        attachments=attachments,
    )

    summary: dict[str, Any] = {
        "title": title,
        "inbox_dir": str(resolved_dir),
        "transcript_files": transcript_files,
        "transcript_abs_paths": transcript_abs_paths,
        "transcript_line_count": total_lines,
        "wechat_article_urls": all_wechat_urls,
        "xiaohongshu_urls": all_xiaohongshu_urls,
        "other_urls": all_other_urls,
        "attachment_paths": [item["abs_path"] for item in attachments],
        "attachments": attachments,
        "preview_text": preview_text,
        "full_transcript_char_count": full_char_count,
        "transcript_truncated": truncated,
    }

    if target_bot:
        summary["target_bot"] = target_bot
    summary_path = resolved_dir / "_summary.json"
    _write_bytes_0600(
        summary_path,
        (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    return summary


def unpack_shared_input(
    inputs: Path | str | Sequence[Path | str],
    *,
    inbox_root: Path | None = None,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    preview_max_chars: int = DEFAULT_PREVIEW_MAX_CHARS,
    cleanup_source: bool = False,
    target_bot: str | None = None,
    bundle_prefix: str = "mac_share",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Safely unpack a shared `.zip` or file(s) into `<inbox_root>/YYYY-MM-DD/<bundle_prefix>_<HHMMSS>_<shortid>/`."""
    clean_prefix = (bundle_prefix or "").strip()
    if not _BUNDLE_PREFIX_RE.match(clean_prefix):
        raise ValueError(f"Invalid bundle_prefix {bundle_prefix!r}; expected lowercase slug like 'mac_share'")
    if isinstance(inputs, (Path, str)):
        raw_list = [Path(inputs)]
    else:
        raw_list = [Path(p) for p in inputs]
    if not raw_list:
        raise ValueError("No input path provided to unpack")

    resolved_inputs: list[Path] = []
    for p in raw_list:
        expanded = p.expanduser()
        if not expanded.exists() and not expanded.is_symlink():
            raise FileNotFoundError(f"Shared input file not found: {expanded}")
        resolved_inputs.append(expanded)

    eff_inbox_root = (inbox_root if inbox_root is not None else default_inbox_root()).expanduser()
    if eff_inbox_root.is_symlink():
        raise UnpackSecurityError(f"Refusing to unpack into symlinked inbox_root: {eff_inbox_root}")

    ts = now or datetime.now().astimezone()
    date_part = ts.strftime("%Y-%m-%d")
    time_part = ts.strftime("%H%M%S")
    short_id = secrets.token_hex(3)

    resolved_root = eff_inbox_root.resolve()
    day_dir = resolved_root / date_part
    _ensure_dir_0700(resolved_root)
    _ensure_dir_0700(day_dir)

    inbox_dir = day_dir / f"{clean_prefix}_{time_part}_{short_id}"
    while inbox_dir.exists():
        short_id = secrets.token_hex(3)
        inbox_dir = day_dir / f"{clean_prefix}_{time_part}_{short_id}"
    _ensure_dir_0700(inbox_dir)

    try:
        if len(resolved_inputs) == 1 and resolved_inputs[0].suffix.lower() == ".zip":
            zpath = resolved_inputs[0]
            st = zpath.lstat()
            if stat.S_ISLNK(st.st_mode):
                raise UnpackSecurityError(f"Symlink ZIP archive rejected: {zpath}")
            _extract_zip_safely(
                zpath,
                inbox_dir,
                max_total_bytes=max_total_bytes,
                max_files=max_files,
            )
        else:
            _copy_single_inputs_safely(
                resolved_inputs,
                inbox_dir,
                max_total_bytes=max_total_bytes,
                max_files=max_files,
            )

        summary = scan_inbox_dir(
            inbox_dir,
            source_hint=resolved_inputs[0].name,
            target_bot=target_bot,
            preview_max_chars=preview_max_chars,
        )
    except Exception:
        shutil.rmtree(inbox_dir, ignore_errors=True)
        raise

    if cleanup_source:
        for src in resolved_inputs:
            try:
                src.unlink(missing_ok=True)
            except OSError:
                pass

    return summary


def parse_older_than_spec(spec: str) -> float:
    """Parse `<N>d` or `<N>h` duration string into positive seconds."""
    m = _DURATION_SPEC_RE.match(spec or "")
    if not m:
        raise ValueError(
            f"Invalid --older-than duration {spec!r}; expected positive '<N>d' or '<N>h' (e.g. '30d', '24h')."
        )
    amount = float(m.group(1))
    unit = m.group(2).lower()
    if amount <= 0.0:
        raise ValueError(
            f"Invalid --older-than duration {spec!r}; duration must be greater than zero."
        )
    multiplier = 86400.0 if unit == "d" else 3600.0
    return amount * multiplier


def _measure_tree_bytes_no_symlinks(root: Path) -> int:
    if root.is_symlink() or not root.is_dir():
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not (base / d).is_symlink()]
        for fname in filenames:
            fpath = base / fname
            try:
                st = fpath.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    return total


def _is_share_bundle_dir(candidate: Path) -> bool:
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    if candidate.name.startswith(("mac_share_", "mobile_drop_")):
        return True
    return (candidate / "_summary.json").is_file() or (candidate / "_handoff.md").is_file()


def _iter_share_bundle_dirs(inbox_root: Path) -> list[Path]:
    if inbox_root.is_symlink() or not inbox_root.is_dir():
        return []
    bundles: list[Path] = []
    try:
        top_entries = sorted(inbox_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in top_entries:
        if child.is_symlink() or not child.is_dir():
            continue
        if _DATE_DIR_RE.match(child.name):
            try:
                sub_entries = sorted(child.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for sub in sub_entries:
                if _is_share_bundle_dir(sub):
                    bundles.append(sub)
        elif _is_share_bundle_dir(child):
            bundles.append(child)
    return bundles


def inspect_inbox_dir(inbox_root: Path) -> dict[str, Any]:
    """Return share bundle directory count and total byte size for `inbox_root` without following symlinks."""
    expanded = inbox_root.expanduser()
    if expanded.is_symlink() or not expanded.is_dir():
        return {
            "dir_count": 0,
            "total_bytes": 0,
            "total_size_human": "0 B",
        }
    bundles = _iter_share_bundle_dirs(expanded)
    total_bytes = _measure_tree_bytes_no_symlinks(expanded)
    return {
        "dir_count": len(bundles),
        "total_bytes": total_bytes,
        "total_size_human": format_human_size(total_bytes),
    }


def prune_inbox_dir(
    inbox_root: Path,
    *,
    older_than: str = "30d",
    dry_run: bool = False,
    now_ts: float | None = None,
    forbidden_roots: Sequence[Path] = (),
) -> dict[str, Any]:
    """Safely prune unpacked share bundle directories inside `inbox_root` older than `older_than`."""
    cutoff_seconds = parse_older_than_spec(older_than)
    clean_spec = older_than.strip()

    expanded = inbox_root.expanduser()
    if expanded.is_symlink():
        raise UnpackSecurityError(f"Refusing to prune symlinked inbox_dir: {expanded}")

    resolved_root = expanded.resolve(strict=False)
    unsafe_targets = {
        Path("/").resolve(),
        Path.home().expanduser().resolve(strict=False),
        Path("/Applications").resolve(strict=False),
        Path("/Users").resolve(strict=False),
        Path("/home").resolve(strict=False),
        Path("/tmp").resolve(strict=False),
        *(p.expanduser().resolve(strict=False) for p in forbidden_roots),
    }
    if resolved_root in unsafe_targets:
        raise UnpackSecurityError(f"Refusing to prune unsafe root directory: {resolved_root}")

    if not expanded.exists():
        return {
            "ok": True,
            "dry_run": dry_run,
            "inbox_dir": str(expanded),
            "older_than": clean_spec,
            "cutoff_seconds": cutoff_seconds,
            "scanned_count": 0,
            "pruned_count": 0,
            "kept_count": 0,
            "reclaimed_bytes": 0,
            "reclaimed_size_human": "0 B",
            "pruned_dirs": [],
            "removed_empty_day_dirs": [],
        }
    if not expanded.is_dir():
        raise UnpackSecurityError(f"inbox_dir is not a directory: {expanded}")

    eff_now = time.time() if now_ts is None else float(now_ts)
    cutoff_ts = eff_now - cutoff_seconds

    bundles = _iter_share_bundle_dirs(resolved_root)
    to_prune: list[tuple[Path, int]] = []
    for bdir in bundles:
        if bdir.is_symlink():
            continue
        resolved_bdir = bdir.resolve(strict=False)
        if resolved_root not in resolved_bdir.parents:
            raise UnpackSecurityError(f"Refusing to prune path outside inbox_dir: {bdir}")
        try:
            mtime = bdir.lstat().st_mtime
        except OSError:
            continue
        if mtime < cutoff_ts:
            to_prune.append((bdir, _measure_tree_bytes_no_symlinks(bdir)))

    reclaimed_bytes = sum(sz for _, sz in to_prune)
    pruned_dirs = [str(p) for p, _ in to_prune]
    removed_day_dirs: list[str] = []

    if not dry_run:
        candidate_day_dirs: set[Path] = set()
        for bdir, _ in to_prune:
            parent = bdir.parent
            if parent != resolved_root and _DATE_DIR_RE.match(parent.name):
                candidate_day_dirs.add(parent)
            shutil.rmtree(bdir)

        for day_dir in sorted(candidate_day_dirs, key=lambda p: p.name):
            if day_dir.is_symlink() or not day_dir.is_dir():
                continue
            if resolved_root not in day_dir.resolve(strict=False).parents:
                continue
            try:
                if not any(day_dir.iterdir()):
                    day_dir.rmdir()
                    removed_day_dirs.append(str(day_dir))
            except OSError:
                pass

    return {
        "ok": True,
        "dry_run": dry_run,
        "inbox_dir": str(resolved_root),
        "older_than": clean_spec,
        "cutoff_seconds": cutoff_seconds,
        "scanned_count": len(bundles),
        "pruned_count": len(to_prune),
        "kept_count": len(bundles) - len(to_prune),
        "reclaimed_bytes": reclaimed_bytes,
        "reclaimed_size_human": format_human_size(reclaimed_bytes),
        "pruned_dirs": pruned_dirs,
        "removed_empty_day_dirs": removed_day_dirs,
    }
