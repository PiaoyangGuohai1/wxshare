"""Mobile cloud-sync / iCloud Drive drop-folder intake (`wxshare intake`)."""

from __future__ import annotations

import errno
import os
import stat
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from wxshare.config import ConfigError, WxshareConfig, expand_user_path, load_config
from wxshare.dispatch import dispatch_to_orca, render_handoff_markdown
from wxshare.unpack import (
    UnpackSecurityError,
    _ensure_dir_0700,
    _open_write_0600,
    _unique_dest_path,
    _write_bytes_0600,
    strip_staging_prefix,
    unpack_shared_input,
)

IGNORED_DROP_SUFFIXES = (
    ".baiduyun.downloading",
    ".crdownload",
    ".downloading",
    ".download",
    ".partial",
    ".icloud",
    ".part",
    ".temp",
    ".tmp",
)


def is_ignored_drop_filename(name: str) -> bool:
    """Return True for dotfiles, AppleDouble files, and incomplete cloud-sync/browser placeholders."""
    cleaned = (name or "").strip()
    if not cleaned or cleaned in {".", ".."}:
        return True
    if cleaned.startswith("."):
        return True
    low = cleaned.lower()
    if low.startswith("~syncthing~"):
        return True
    return any(low.endswith(sfx) for sfx in IGNORED_DROP_SUFFIXES)


def _archive_source_into_bundle(src: Path, bundle_dir: Path) -> Path:
    """Move processed source file into `<bundle_dir>/_source/<name>` with `0700` dir and `0600` file perms."""
    st = src.lstat()
    if stat.S_ISLNK(st.st_mode):
        raise UnpackSecurityError(f"Refusing to move symlink source file: {src}")
    if not stat.S_ISREG(st.st_mode):
        raise UnpackSecurityError(f"Refusing to move non-regular source file: {src}")

    source_dir = bundle_dir / "_source"
    _ensure_dir_0700(source_dir)
    clean_name = strip_staging_prefix(src.name)
    dest = _unique_dest_path(source_dir, [clean_name])

    try:
        os.replace(src, dest)
        os.chmod(dest, 0o600)
        return dest
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise

    with src.open("rb") as src_fh, _open_write_0600(dest) as dst_fh:
        while True:
            chunk = src_fh.read(65536)
            if not chunk:
                break
            dst_fh.write(chunk)
    src.unlink()
    return dest


def intake_drop_dir(
    drop_dir: Path | str | None = None,
    *,
    config: WxshareConfig | None = None,
    inbox_root: Path | None = None,
    dispatch: bool = False,
    target: str = "",
    instruction: str = "",
    new_chat: bool = False,
    keep_source: bool = False,
    dry_run: bool = False,
    notify: bool = True,
    orca_bin: Path | None = None,
    home: Path | None = None,
    now: datetime | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Unpack mobile exported `.zip`/files from `drop_dir` into `inbox_dir/YYYY-MM-DD/mobile_drop_*/`."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    cfg = config if config is not None else load_config(home=eff_home)

    raw_drop: Path | str | None = drop_dir
    if raw_drop is None or not str(raw_drop).strip():
        raw_drop = cfg.drop_dir
    if raw_drop is None or not str(raw_drop).strip():
        raise ConfigError(
            "No drop directory specified. Pass `wxshare intake <drop_dir>` "
            "or set `drop_dir` in ~/.config/wxshare/config.toml / WXSHARE_DROP_DIR."
        )

    drop_path = expand_user_path(raw_drop, home=eff_home)
    if drop_path.is_symlink():
        raise UnpackSecurityError(f"Refusing to intake from symlinked drop_dir: {drop_path}")
    if not drop_path.exists():
        raise FileNotFoundError(f"Drop directory does not exist: {drop_path}")
    if not drop_path.is_dir():
        raise ValueError(f"Drop path is not a directory: {drop_path}")

    eff_inbox = (inbox_root if inbox_root is not None else cfg.inbox_dir).expanduser()
    if eff_inbox.is_symlink():
        raise UnpackSecurityError(f"Refusing to unpack into symlinked inbox_dir: {eff_inbox}")

    drop_resolved = drop_path.resolve()
    inbox_resolved = eff_inbox.resolve(strict=False)
    if (
        drop_resolved == inbox_resolved
        or inbox_resolved in drop_resolved.parents
        or drop_resolved in inbox_resolved.parents
    ):
        raise UnpackSecurityError(
            f"drop_dir ({drop_resolved}) and inbox_dir ({inbox_resolved}) must not overlap."
        )

    entries = sorted(drop_resolved.iterdir(), key=lambda p: p.name)
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    dispatched_count = 0

    for entry in entries:
        name = entry.name
        if is_ignored_drop_filename(name):
            skipped.append({"name": name, "path": str(entry), "reason": "placeholder_or_hidden"})
            continue

        try:
            st = entry.lstat()
        except OSError as exc:
            errors.append({"name": name, "path": str(entry), "error": str(exc)})
            continue

        if stat.S_ISDIR(st.st_mode):
            skipped.append({"name": name, "path": str(entry), "reason": "subdirectory"})
            continue

        try:
            summary = unpack_shared_input(
                entry,
                inbox_root=eff_inbox,
                max_total_bytes=cfg.max_total_bytes,
                max_files=cfg.max_files,
                preview_max_chars=cfg.preview_max_chars,
                cleanup_source=False,
                bundle_prefix="mobile_drop",
                now=now,
            )
            bundle_dir = Path(summary["inbox_dir"])
            handoff_path = bundle_dir / "_handoff.md"
            handoff_md = render_handoff_markdown(
                summary,
                note=instruction,
                prompt_template=cfg.prompt_template,
                inline_max_chars=cfg.preview_max_chars,
                home=eff_home,
            )
            _write_bytes_0600(handoff_path, handoff_md.encode("utf-8"))

            archived_source: Path | None = None
            if not keep_source:
                archived_source = _archive_source_into_bundle(entry, bundle_dir)
        except (UnpackSecurityError, ValueError, OSError) as exc:
            errors.append({"name": name, "path": str(entry), "error": str(exc)})
            continue

        dispatch_res: dict[str, Any] | None = None
        if dispatch:
            try:
                dispatch_res = dispatch_to_orca(
                    inbox_dir=bundle_dir,
                    bot=target,
                    note=instruction,
                    new_chat=new_chat,
                    dry_run=dry_run,
                    config=cfg,
                    orca_bin=orca_bin,
                    home=eff_home,
                    notify=notify,
                    runner=runner,
                )
                dispatched_count += 1
            except Exception as exc:
                errors.append(
                    {
                        "name": name,
                        "path": str(entry),
                        "inbox_dir": str(bundle_dir),
                        "error": f"dispatch failed: {exc}",
                    }
                )

        items.append(
            {
                "source_path": str(entry),
                "archived_source_path": str(archived_source) if archived_source else None,
                "title": summary["title"],
                "inbox_dir": str(bundle_dir),
                "handoff_path": str(handoff_path),
                "transcript_files": summary["transcript_files"],
                "transcript_line_count": summary["transcript_line_count"],
                "wechat_article_urls": summary["wechat_article_urls"],
                "xiaohongshu_urls": summary.get("xiaohongshu_urls", []),
                "other_urls": summary["other_urls"],
                "attachment_count": len(summary["attachments"]),
                "dispatch": dispatch_res,
            }
        )

    return {
        "ok": len(errors) == 0,
        "drop_dir": str(drop_resolved),
        "inbox_root": str(inbox_resolved),
        "keep_source": bool(keep_source),
        "dispatch_requested": bool(dispatch),
        "processed_count": len(items),
        "dispatched_count": dispatched_count,
        "skipped_count": len(skipped),
        "error_count": len(errors),
        "items": items,
        "skipped": skipped,
        "errors": errors,
    }
