"""Comprehensive diagnostics (`wxshare doctor`) for macOS, Xcode CLT, Orca, bots, app bundle, and inbox."""

from __future__ import annotations

import os
import platform
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from wxshare.bots import discover_bots, discover_targets, resolve_legacy_bot
from wxshare.config import (
    DEFAULT_EXTENSION_NAME,
    ConfigError,
    WxshareConfig,
    load_config,
)
from wxshare.installer import read_app_bundle_id, resolve_wxshare_cli_path
from wxshare.unpack import inspect_inbox_dir


def parse_pluginkit_output(output: str) -> dict[str, dict[str, Any]]:
    """Parse `pluginkit -m -v -p com.apple.share-services` output keyed by bundle identifier."""
    found: dict[str, dict[str, Any]] = {}
    for raw_line in (output or "").splitlines():
        if not raw_line.strip():
            continue
        state_char = raw_line[0] if raw_line else " "
        rest = (
            raw_line[1:].strip()
            if raw_line and raw_line[0] in ("+", "-", "!", " ")
            else raw_line.strip()
        )
        m = re.match(r"^([A-Za-z0-9._-]+)\(([^)]*)\)\s+(\S+)\s+(.+?)\s+(/\S.*)$", rest)
        if not m:
            continue
        bundle_id, version, uuid_str, timestamp, ext_path = m.groups()
        found[bundle_id] = {
            "bundle_id": bundle_id,
            "version": version,
            "uuid": uuid_str,
            "timestamp": timestamp.strip(),
            "path": ext_path.strip(),
            "registered": True,
            "enabled": state_char == "+",
            "state_flag": state_char.strip() or "default",
        }
    return found


def _parse_macos_major_minor(ver_str: str) -> tuple[int, int]:
    parts = [p for p in (ver_str or "").split(".") if p.isdigit()]
    if not parts:
        return (0, 0)
    major = int(parts[0])
    minor = int(parts[1]) if len(parts) > 1 else 0
    return (major, minor)


def collect_doctor_report(
    *,
    config: WxshareConfig | None = None,
    app_path: Path | None = None,
    orca_bin: Path | None = None,
    inbox_root: Path | None = None,
    home: Path | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Run all `wxshare doctor` checks and return a structured health report."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    cfg = config if config is not None else load_config(home=eff_home)

    eff_app_path = Path(app_path).expanduser() if app_path is not None else cfg.app_install_path
    eff_orca_bin = Path(orca_bin).expanduser() if orca_bin is not None else cfg.orca_bin
    ext_ids = cfg.legacy_extension_ids or (cfg.extension_bundle_id,)
    expected_host = ext_ids[0].rsplit(".", 1)[0]

    # 1. macOS check
    is_darwin = sys.platform == "darwin"
    mac_ver = platform.mac_ver()[0] if is_darwin else ""
    major, _ = _parse_macos_major_minor(mac_ver)
    macos_ok = is_darwin and major >= 13

    # 2. Xcode Command Line Tools (`swiftc`, `codesign`, `pluginkit`, `iconutil`, `plutil`)
    required_tools = ("swiftc", "codesign", "pluginkit", "iconutil", "plutil")
    tools_status: dict[str, dict[str, Any]] = {}
    for tname in required_tools:
        resolved = shutil.which(tname) or f"/usr/bin/{tname}"
        ok = Path(resolved).is_file() and os.access(resolved, os.X_OK)
        tools_status[tname] = {"path": resolved, "ok": ok}
    clt_ok = all(item["ok"] for item in tools_status.values())

    # 3. Orca CLI & wxshare CLI
    orca_ok = eff_orca_bin.is_file() and os.access(eff_orca_bin, os.X_OK)
    wxshare_bin = resolve_wxshare_cli_path(eff_home)
    wxshare_bin_ok = Path(wxshare_bin).is_file() and os.access(wxshare_bin, os.X_OK)

    # 4. Config & unified target / Orca bot discovery
    cfg_exists = cfg.config_path.is_file()
    cfg_mode_ok = True
    cfg_mode_octal = None
    if cfg_exists:
        mode = stat.S_IMODE(cfg.config_path.stat().st_mode)
        cfg_mode_octal = f"0{mode:03o}"
        cfg_mode_ok = (mode & 0o077) == 0

    bots_error: str | None = None
    bots_info: dict[str, Any]
    targets_info: dict[str, Any]
    non_orca_configured = False
    try:
        disc = discover_bots(cfg, home=eff_home, orca_bin=eff_orca_bin, runner=runner)
        tdisc = discover_targets(cfg, home=eff_home, orca_bin=eff_orca_bin, runner=runner)
        for slug in cfg.legacy_bot_slugs:
            resolve_legacy_bot(slug, cfg, tdisc)
        bots_info = disc.to_dict()
        targets_info = tdisc.to_dict()
        bots_ok = len(tdisc.targets) >= 1
        non_orca_configured = bool(
            any(
                t.kind in ("command", "inbox")
                for t in tdisc.targets[: tdisc.explicit_target_count]
            )
            or cfg.default_target.strip().lower() == "inbox"
            or (cfg.auto_discover_orca is False)
        )
    except ConfigError as exc:
        bots_error = str(exc)
        bots_info = {"source": "error", "source_detail": bots_error, "default_bot": "", "bots": []}
        targets_info = {
            "default_target": "",
            "explicit_target_count": 0,
            "orca_target_count": 0,
            "orca_source": "error",
            "orca_source_detail": bots_error,
            "targets": [],
        }
        bots_ok = False

    orca_optional = non_orca_configured and not cfg.legacy_extension_ids
    orca_effective_ok = orca_ok or orca_optional

    # 5. Installed .app bundle, embedded extensions and codesign
    app_exists = eff_app_path.is_dir() and not eff_app_path.is_symlink()
    plugins = eff_app_path / "Contents" / "PlugIns"
    if cfg.legacy_extension_ids:
        embedded = {read_app_bundle_id(p) for p in plugins.glob("*.appex") if not p.is_symlink()}
        appex_exists = all(ext_id in embedded for ext_id in ext_ids)
    else:
        appex_exists = (plugins / f"{DEFAULT_EXTENSION_NAME}.appex").is_dir()
    installed_bundle_id = read_app_bundle_id(eff_app_path) if app_exists else None
    bundle_id_ok = installed_bundle_id == expected_host

    codesign_ok = False
    codesign_detail = "app not installed"
    if app_exists and tools_status["codesign"]["ok"]:
        try:
            cs_proc = runner(
                [tools_status["codesign"]["path"], "--verify", "--deep", "--strict", str(eff_app_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            codesign_ok = getattr(cs_proc, "returncode", 1) == 0
            codesign_detail = (
                getattr(cs_proc, "stderr", "") or getattr(cs_proc, "stdout", "") or "verified"
            ).strip()
        except Exception as exc:
            codesign_detail = str(exc)

    # 6. PlugInKit registration
    pk_parsed = {}
    if tools_status["pluginkit"]["ok"]:
        try:
            pk_proc = runner(
                [tools_status["pluginkit"]["path"], "-m", "-v", "-p", "com.apple.share-services"],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if getattr(pk_proc, "returncode", 1) == 0:
                pk_parsed = parse_pluginkit_output(getattr(pk_proc, "stdout", "") or "")
        except Exception:
            pass
    extensions = {}
    for ext_id in ext_ids:
        extensions[ext_id] = pk_parsed.get(ext_id, {
            "bundle_id": ext_id, "registered": False, "enabled": False, "path": "",
        })

    # 7. Inbox directory & permissions
    inbox_path = (inbox_root or cfg.inbox_dir).expanduser()
    inbox_symlink = inbox_path.is_symlink()
    inbox_exists = inbox_path.is_dir() and not inbox_symlink
    inbox_mode_octal: str | None = None
    inbox_perms_ok = not inbox_symlink
    inbox_writable = False
    if inbox_exists:
        imode = stat.S_IMODE(inbox_path.stat().st_mode)
        inbox_mode_octal = f"0{imode:03o}"
        inbox_perms_ok = (imode & 0o077) == 0
        inbox_writable = os.access(inbox_path, os.W_OK | os.X_OK)
    elif not inbox_symlink:
        # Check nearest existing ancestor is writable so first share can create inbox_dir
        anc = inbox_path.parent
        while not anc.exists() and anc != anc.parent:
            anc = anc.parent
        inbox_writable = anc.is_dir() and os.access(anc, os.W_OK | os.X_OK)

    inbox_ok = (not inbox_symlink) and inbox_perms_ok and inbox_writable
    inbox_stats = (
        inspect_inbox_dir(inbox_path)
        if inbox_exists
        else {"dir_count": 0, "total_bytes": 0, "total_size_human": "0 B"}
    )

    healthy = bool(
        macos_ok
        and clt_ok
        and orca_effective_ok
        and bots_ok
        and app_exists
        and appex_exists
        and bundle_id_ok
        and codesign_ok
        and all(ext["registered"] and ext["enabled"] for ext in extensions.values())
        and (not cfg.legacy_extension_ids or wxshare_bin_ok)
        and inbox_ok
    )

    return {
        "healthy": healthy,
        "macos": {
            "platform": sys.platform,
            "version": mac_ver,
            "ok": macos_ok,
        },
        "xcode_clt": {
            "ok": clt_ok,
            "tools": tools_status,
        },
        "wxshare_cli": {
            "path": wxshare_bin,
            "ok": wxshare_bin_ok,
        },
        "orca_cli": {
            "path": str(eff_orca_bin),
            "ok": orca_ok,
            "optional": orca_optional,
        },
        "config": {
            "path": str(cfg.config_path),
            "exists": cfg_exists,
            "mode": cfg_mode_octal,
            "mode_ok": cfg_mode_ok,
        },
        "bots": {
            "ok": bots_ok,
            "error": bots_error,
            **bots_info,
        },
        "targets": {
            "ok": bots_ok,
            "error": bots_error,
            **targets_info,
        },
        "app_bundle": {
            "path": str(eff_app_path),
            "installed": app_exists,
            "appex_present": appex_exists,
            "expected_bundle_id": expected_host,
            "actual_bundle_id": installed_bundle_id,
            "bundle_id_ok": bundle_id_ok,
            "codesign_ok": codesign_ok,
            "codesign_detail": codesign_detail,
        },
        "extension": extensions[ext_ids[0]],
        "extensions": extensions,
        "inbox_dir": {
            "path": str(inbox_path),
            "exists": inbox_exists,
            "is_symlink": inbox_symlink,
            "mode": inbox_mode_octal,
            "permissions_ok": inbox_perms_ok,
            "writable": inbox_writable,
            "dir_count": inbox_stats["dir_count"],
            "total_bytes": inbox_stats["total_bytes"],
            "total_size_human": inbox_stats["total_size_human"],
            "ok": inbox_ok,
        },
    }
