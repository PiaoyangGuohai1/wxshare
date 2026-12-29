"""Command-line interface for `wxshare`: init, install, doctor, update, uninstall, target, bots, inbox, intake, unpack, dispatch."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from wxshare import __version__
from wxshare.bots import (
    candidate_wxclaw_bots_files,
    discover_bots,
    discover_targets,
    parse_targets_data,
    resolve_legacy_bot,
    resolve_target,
    validate_target_slug,
)
from wxshare.config import (
    COMMAND_PRESETS,
    DEFAULT_MAX_IDLE_HOURS,
    VALID_COMMAND_MODES,
    VALID_TARGET_KINDS,
    ConfigError,
    load_config,
    load_prefs,
    read_raw_config_dict,
    render_starter_config_toml,
    save_prefs,
    write_raw_config_dict,
)
from wxshare.dispatch import dispatch_to_orca
from wxshare.doctor import collect_doctor_report
from wxshare.installer import (
    InstallerError,
    build_and_install_app,
    uninstall_app,
)
from wxshare.intake import intake_drop_dir
from wxshare.unpack import (
    UnpackSecurityError,
    _ensure_dir_0700,
    _write_bytes_0600,
    legacy_staging_bot,
    prune_inbox_dir,
    unpack_shared_input,
)
from wxshare.updater import (
    UpdaterError,
    check_for_updates,
    run_update,
)


def _prompt_with_default(prompt_label: str, default_val: str) -> str:
    shown = f" [{default_val}]" if default_val else ""
    try:
        ans = input(f"{prompt_label}{shown}: ").strip()
    except EOFError:
        return default_val
    return ans if ans else default_val


def cmd_init(args: argparse.Namespace) -> int:
    try:
        base_cfg = load_config(args.config or None)
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare init error: {exc}", file=sys.stderr)
        return 1

    target_cfg_path = base_cfg.config_path
    target_cfg_dir = target_cfg_path.parent

    # Detect existing shared wxclaw bots.json if present
    detected_wxclaw_bots = ""
    for cand in candidate_wxclaw_bots_files():
        if cand.is_file():
            detected_wxclaw_bots = str(cand)
            break

    disc = discover_bots(base_cfg)
    interactive = sys.stdin.isatty() and not args.yes and not args.json

    default_inbox_str = args.inbox_dir or "~/.local/share/wxshare/inbox"
    default_bots_file_str = args.bots_file or "auto"
    default_bot_str = args.default_bot or disc.default_bot

    if interactive and (not target_cfg_path.exists() or args.force):
        print("Configuring wxshare (~/.config/wxshare/config.toml):")
        if detected_wxclaw_bots:
            print(f"  Detected shared wxclaw bots.json: {detected_wxclaw_bots}")
        default_inbox_str = _prompt_with_default("  Inbox directory (UNTRUSTED DATA)", default_inbox_str)
        default_bots_file_str = _prompt_with_default(
            "  Bots file ('auto' shares wxclaw bots.json / `orca bot list`)",
            default_bots_file_str,
        )
        slugs_preview = ", ".join(b.slug for b in disc.bots)
        default_bot_str = _prompt_with_default(
            f"  Default bot slug ({slugs_preview})",
            default_bot_str,
        )

    try:
        rendered_toml = render_starter_config_toml(
            inbox_dir=default_inbox_str,
            bots_file=default_bots_file_str,
            default_bot=default_bot_str,
            bundle_id_prefix=args.bundle_id_prefix or base_cfg.bundle_id_prefix,
            extension_display_name=args.display_name or base_cfg.extension_display_name,
        )
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare init error: {exc}", file=sys.stderr)
        return 1

    created = False
    try:
        _ensure_dir_0700(target_cfg_dir)
        if not target_cfg_path.exists() or args.force:
            _write_bytes_0600(target_cfg_path, rendered_toml.encode("utf-8"))
            created = True
        else:
            os.chmod(target_cfg_path, 0o600)

        final_cfg = load_config(target_cfg_path)
        _ensure_dir_0700(final_cfg.state_dir)
        _ensure_dir_0700(final_cfg.inbox_dir)
        final_disc = discover_bots(final_cfg)
    except (ConfigError, UnpackSecurityError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare init error: {exc}", file=sys.stderr)
        return 1

    payload: dict[str, Any] = {
        "ok": True,
        "config_path": str(final_cfg.config_path),
        "config_created": created,
        "state_dir": str(final_cfg.state_dir),
        "inbox_dir": str(final_cfg.inbox_dir),
        "bots_source": final_disc.source,
        "bots_source_detail": final_disc.source_detail,
        "default_bot": final_disc.default_bot,
        "bots": [b.to_dict() for b in final_disc.bots],
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        action_word = "Created" if created else "Preserved existing"
        print(f"{action_word} config: {final_cfg.config_path} (chmod 0600)")
        print(f"Inbox directory:  {final_cfg.inbox_dir} (chmod 0700)")
        print(f"Bots source:      {final_disc.source} ({final_disc.source_detail})")
        print(
            "Discovered bots:  "
            + ", ".join(f"{b.slug} -> {b.orca_target}" for b in final_disc.bots)
        )
        print("Next step:        wxshare install")
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        result = build_and_install_app(
            config=cfg,
            dest=args.dest or None,
            register=not args.no_register,
            display_name=args.display_name or None,
            bundle_id_prefix=args.bundle_id_prefix or None,
            sign_identity=args.sign_identity or None,
            force=args.force,
        )
    except (ConfigError, InstallerError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare install error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Installed host app:   {result['dest_app']} ({result['host_bundle_id']})")
        print(f"Installed extension:  {result['appex_path']} ({result['extension_bundle_id']})")
        print(f"Share menu label:     {result['display_name']}")
        print(f"Architectures:        {', '.join(result['architectures'])}")
        print(
            f"PlugInKit status:     {'registered & enabled' if result['registered'] else 'skipped (--no-register)'}"
        )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"healthy": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare doctor error: {exc}", file=sys.stderr)
        return 1

    report = collect_doctor_report(
        config=cfg,
        app_path=Path(args.app_path) if args.app_path else None,
        orca_bin=Path(args.orca_bin) if args.orca_bin else None,
        inbox_root=Path(args.inbox_root) if args.inbox_root else None,
    )
    if args.cmd == "status":
        app = report["app_bundle"]
        report.update(
            app_path=app["path"], app_installed=app["installed"], appex_bundles_present=app["appex_present"],
            codesign_ok=app["codesign_ok"], codesign_detail=app["codesign_detail"],
            orca_bin=report["orca_cli"]["path"], orca_reachable=report["orca_cli"]["ok"],
            wxshare_bin=report["wxshare_cli"]["path"], wxshare_bin_reachable=report["wxshare_cli"]["ok"],
            inbox_root=report["inbox_dir"]["path"], inbox_root_exists=report["inbox_dir"]["exists"],
        )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["healthy"] else 1

    state_word = "HEALTHY" if report["healthy"] else "ATTENTION NEEDED"
    print(f"wxshare doctor: {state_word}")

    macos = report["macos"]
    print(f"  [{'OK' if macos['ok'] else 'FAIL'}] macOS:       {macos['platform']} {macos['version'] or 'unknown'} (requires >= 13.0)")

    clt = report["xcode_clt"]
    missing_tools = [k for k, v in clt["tools"].items() if not v["ok"]]
    clt_detail = "all build/signing tools ready" if clt["ok"] else f"missing: {', '.join(missing_tools)}"
    print(f"  [{'OK' if clt['ok'] else 'FAIL'}] Xcode CLT:   {clt_detail}")

    orca_info = report["orca_cli"]
    if orca_info["ok"]:
        print(f"  [OK] Orca CLI:    {orca_info['path']}")
    elif orca_info.get("optional"):
        print(
            f"  [OK] Orca CLI:    {orca_info['path']} "
            "(not installed — optional because non-Orca targets are configured)"
        )
    else:
        print(f"  [FAIL] Orca CLI:    {orca_info['path']}")

    wx_cli = report["wxshare_cli"]
    print(f"  [{'OK' if wx_cli['ok'] else 'WARN'}] wxshare CLI: {wx_cli['path']}")

    cfg_info = report["config"]
    if cfg_info["exists"]:
        cfg_tag = "OK" if cfg_info["mode_ok"] else "WARN"
        print(f"  [{cfg_tag}] Config:      {cfg_info['path']} (mode {cfg_info['mode']})")
    else:
        print(f"  [OK] Config:      using built-in defaults (run `wxshare init` to create {cfg_info['path']})")

    targets_info = report.get("targets") or {}
    if targets_info.get("ok"):
        target_summary = ", ".join(
            t.get("badge_display") or f"{t['display']} [{t.get('kind', 'orca')}]"
            for t in targets_info.get("targets", [])
        )
        print(
            f"  [OK] Targets:     {target_summary} "
            f"(default: {targets_info.get('default_target')})"
        )
    else:
        bots_info = report["bots"]
        if bots_info["ok"]:
            bot_summary = ", ".join(f"{b['slug']} ({b['orca_target']})" for b in bots_info["bots"])
            print(f"  [OK] Bots:        [{bots_info['source']}] {bot_summary} (default: {bots_info['default_bot']})")
        else:
            print(f"  [FAIL] Targets:     {bots_info.get('error') or 'no targets discovered'}")

    app = report["app_bundle"]
    if app["installed"]:
        app_ok = app["appex_present"] and app["bundle_id_ok"] and app["codesign_ok"]
        print(
            f"  [{'OK' if app_ok else 'FAIL'}] App bundle:  {app['path']} "
            f"(bundle_id={app['actual_bundle_id']}, codesign={'ok' if app['codesign_ok'] else 'FAIL'})"
        )
    else:
        print(f"  [FAIL] App bundle:  {app['path']} (not installed — run `wxshare install`)")

    for ext in report["extensions"].values():
        ext_ok = bool(ext.get("registered") and ext.get("enabled"))
        ext_state = "enabled" if ext_ok else ("registered (disabled)" if ext.get("registered") else "not registered")
        print(f"  [{'OK' if ext_ok else 'FAIL'}] Extension:   {ext['bundle_id']} ({ext_state})")

    inbox = report["inbox_dir"]
    inbox_desc = (
        f"exists (mode {inbox['mode']}, {inbox.get('dir_count', 0)} share dir(s), {inbox.get('total_size_human', '0 B')})"
        if inbox["exists"]
        else ("writable parent (will create on first share)" if inbox["writable"] else "NOT writable")
    )
    print(f"  [{'OK' if inbox['ok'] else 'FAIL'}] Inbox dir:   {inbox['path']} ({inbox_desc})")

    return 0 if report["healthy"] else 1


def cmd_update(args: argparse.Namespace) -> int:
    try:
        if args.config:
            load_config(args.config)
        if args.check:
            result = check_for_updates(ref=args.ref or None)
        else:
            result = run_update(
                config_arg=args.config or "",
                ref=args.ref or None,
                no_post=bool(args.no_post),
            )
    except (ConfigError, UpdaterError, OSError) as exc:
        if args.json:
            err_payload: dict[str, Any] = {"ok": False, "error": str(exc)}
            if isinstance(exc, UpdaterError) and exc.fallback_commands:
                err_payload["fallback_commands"] = list(exc.fallback_commands)
            print(json.dumps(err_payload, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare update error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.check:
        mode_detail = result["install_mode"]
        if result["install_mode"] == "editable":
            loc_parts = [result["source_dir"]]
            if result.get("local_branch"):
                loc_parts.append(f"branch {result['local_branch']}")
            if result.get("local_commit"):
                loc_parts.append(f"HEAD {result['local_commit'][:12]}")
            mode_detail = f"editable ({', '.join(loc_parts)})"
        elif result.get("local_commit"):
            mode_detail = f"packaged (commit {result['local_commit'][:12]})"

        print("wxshare update --check:")
        print(f"  Install mode:      {mode_detail}")
        print(f"  Installed version: {result['installed_version']}")
        if result["remote_source"] == "github_release":
            print(f"  Latest release:    {result['latest_tag']} ({result['remote_url']})")
            if result["update_available"]:
                print(
                    f"  Status:            Update available "
                    f"({result['installed_version']} -> {result['latest_version']}). "
                    "Run `wxshare update` to upgrade."
                )
            else:
                print(f"  Status:            Up to date ({result['installed_version']}).")
        else:
            short_remote = (result.get("remote_commit") or "")[:12]
            ref_name = result.get("ref") or "main"
            print(f"  Remote commit:     {short_remote} ({ref_name})")
            if result["update_available"] is True:
                short_local = (result.get("local_commit") or "unknown")[:12]
                print(
                    f"  Status:            Update available ({short_local} -> {short_remote}). "
                    "Run `wxshare update` to upgrade."
                )
            elif result["update_available"] is False:
                print(f"  Status:            Up to date ({short_remote}).")
            else:
                print(
                    f"  Status:            Remote {ref_name} HEAD is {short_remote} "
                    "(local commit SHA unavailable; run `wxshare update` to sync)."
                )
        return 0

    if result["action"] == "fetch_ref":
        print(f"Fetched origin tags/refs for editable checkout: {result['source_dir']}")
        if result.get("guidance"):
            print(f"Guidance:    {result['guidance']}")
        return 0

    ver_summary = (
        f"{result['previous_version']} -> {result['current_version']}"
        if result["previous_version"] != result["current_version"]
        else str(result["current_version"])
    )
    print(f"Updated wxshare ({result['install_mode']}): {ver_summary}")
    post = result["post_update"]
    if post["skipped"]:
        print(f"Post-update: skipped ({post['reason']})")
    else:
        if post["app_reinstalled"]:
            print(f"App bundle:  rebuilt & re-registered {post['app_path']}")
        else:
            print(f"App bundle:  skipped ({post['app_path']} not installed)")
        if post["doctor_ran"]:
            doc_word = (
                "HEALTHY"
                if post["doctor_healthy"]
                else "ATTENTION NEEDED (run `wxshare doctor`)"
            )
            print(f"Doctor:      {doc_word}")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare uninstall error: {exc}", file=sys.stderr)
        return 1

    target_app = Path(args.app_path).expanduser() if args.app_path else cfg.app_install_path
    if not args.yes and not args.dry_run:
        if not sys.stdin.isatty():
            msg = "Refusing non-interactive uninstall without --yes (or pass --dry-run to preview)."
            if args.json:
                print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False), file=sys.stderr)
            else:
                print(f"wxshare uninstall: {msg}", file=sys.stderr)
            return 1

        scope = f"{target_app}"
        if args.purge_data:
            scope += f", {cfg.config_dir}, and {cfg.state_dir}"
        try:
            confirm = input(f"Uninstall {scope}? [y/N]: ").strip().lower()
        except EOFError:
            confirm = ""
        if confirm not in ("y", "yes"):
            print("Aborted.")
            return 1

    try:
        result = uninstall_app(
            config=cfg,
            app_path=target_app,
            purge_data=args.purge_data,
            dry_run=args.dry_run,
        )
    except (InstallerError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare uninstall error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        prefix = "[DRY-RUN] " if result["dry_run"] else ""
        if result["removed_paths"]:
            for p in result["removed_paths"]:
                print(f"{prefix}Removed: {p}")
        else:
            print(f"{prefix}Nothing to remove at {result['app_path']}.")
        if result["preserved_external_inbox"]:
            print(
                f"{prefix}Preserved shared external inbox directory: {result['preserved_external_inbox']}"
            )
        print(f"To remove the CLI tool itself, run: {result['cli_uninstall_hint']}")
    return 0


def _format_target_line_detail(item: dict[str, Any]) -> str:
    kind = item.get("kind") or "orca"
    if kind == "orca":
        return f"-> {item.get('orca_target') or ''}"
    if kind == "command":
        mode = item.get("mode") or "terminal"
        preset = item.get("preset") or ""
        argv_str = " ".join(item.get("argv") or [])
        preset_tag = f"preset={preset}, " if preset else ""
        return f"({preset_tag}mode={mode}: {argv_str})"
    return "(local unpack + clipboard prompt)"


def cmd_bots(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        orca_override = Path(args.orca_bin) if args.orca_bin else None
        disc = discover_bots(cfg, orca_bin=orca_override)
        tdisc = discover_targets(cfg, orca_bin=orca_override)
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare bots error: {exc}", file=sys.stderr)
        return 1

    bots_configured = bool(
        (disc.source != "fallback_default")
        or tdisc.explicit_target_count > 0
        or cfg.default_bot.strip()
        or str(load_prefs(cfg.state_dir).get("last_bot") or "").strip()
    )
    payload = {
        "ok": True,
        "state_dir": str(cfg.state_dir),
        "zero_popup": cfg.zero_popup,
        "max_idle_hours": cfg.max_idle_hours,
        "bots_configured": bots_configured,
        "default_target": tdisc.default_target,
        "targets": [t.to_dict() for t in tdisc.targets],
        **disc.to_dict(),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Default target: {tdisc.default_target}")
        print(f"Orca source:    {tdisc.orca_source} ({tdisc.orca_source_detail})")
        for t in tdisc.targets:
            td = t.to_dict()
            marker = "*" if t.slug == tdisc.default_target else " "
            print(f"  [{marker}] {t.slug:<16} {t.badge_display} {_format_target_line_detail(td)}")
    return 0


def cmd_target_list(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        orca_override = Path(args.orca_bin) if args.orca_bin else None
        tdisc = discover_targets(cfg, orca_bin=orca_override)
    except ConfigError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare target list error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "state_dir": str(cfg.state_dir),
        "zero_popup": cfg.zero_popup,
        "max_idle_hours": cfg.max_idle_hours,
        "bots_configured": True,
        **tdisc.to_dict(),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Default target: {tdisc.default_target}")
        print(f"Orca source:    {tdisc.orca_source} ({tdisc.orca_source_detail})")
        for t in tdisc.targets:
            td = t.to_dict()
            marker = "*" if t.slug == tdisc.default_target else " "
            print(f"  [{marker}] {t.slug:<16} {t.badge_display} {_format_target_line_detail(td)}")
    return 0


def cmd_target_add(args: argparse.Namespace, extra_argv: list[str] | None = None) -> int:
    try:
        cfg = load_config(args.config or None)
        slug = validate_target_slug(args.slug)

        cmd_argv: list[str] = list(args.argv or [])
        if extra_argv:
            cmd_argv.extend(extra_argv)
        if cmd_argv and cmd_argv[0] == "--":
            cmd_argv = cmd_argv[1:]

        raw_kind = (args.kind or "").strip().lower()
        if not raw_kind:
            if args.preset or cmd_argv:
                raw_kind = "command"
            elif args.orca_bot:
                raw_kind = "orca"
            elif slug == "inbox":
                raw_kind = "inbox"
            else:
                raise ConfigError(
                    "Specify --kind <orca|command|inbox> (or pass --preset / --orca-bot)."
                )

        if raw_kind not in VALID_TARGET_KINDS:
            raise ConfigError(
                f"Invalid --kind {raw_kind!r}; expected one of: {', '.join(VALID_TARGET_KINDS)}"
            )

        entry: dict[str, Any] = {"slug": slug, "kind": raw_kind}
        if raw_kind == "orca":
            if args.preset or cmd_argv:
                raise ConfigError("--preset and command argv are only valid with --kind command")
            bot_ref = (args.orca_bot or args.display or slug).strip()
            orca_target = bot_ref if bot_ref.startswith("bot:") else f"bot:{bot_ref}"
            bot_name = orca_target[4:].strip()
            entry["display"] = (args.display or bot_name or slug).strip()
            entry["orca_target"] = orca_target
        elif raw_kind == "command":
            preset = (args.preset or "").strip().lower()
            if preset and preset not in COMMAND_PRESETS:
                raise ConfigError(
                    f"Unknown --preset {preset!r}; expected one of: {', '.join(sorted(COMMAND_PRESETS))}"
                )
            preset_meta = COMMAND_PRESETS.get(preset, {})
            mode = (args.mode or preset_meta.get("default_mode") or "terminal").strip().lower()
            if mode not in VALID_COMMAND_MODES:
                raise ConfigError(f"Invalid --mode {mode!r}; expected 'terminal' or 'background'")
            entry["display"] = (args.display or preset_meta.get("display") or slug).strip()
            if preset:
                entry["preset"] = preset
            entry["mode"] = mode
            if cmd_argv:
                entry["argv"] = cmd_argv
            elif not preset:
                raise ConfigError(
                    "Command target requires --preset (claude|codex|gemini|agy|opencode) "
                    "or an explicit `-- <argv...>` command."
                )
            if args.cwd:
                entry["cwd"] = args.cwd.strip()
        else:
            # inbox
            if args.preset or cmd_argv or args.orca_bot:
                raise ConfigError("--preset, --orca-bot, and command argv are not valid with --kind inbox")
            entry["display"] = (args.display or "Inbox Only").strip()

        parsed_list, _ = parse_targets_data([entry], source_label="CLI")
        if not parsed_list:
            raise ConfigError("Failed to construct target entry")
        validated_target = parsed_list[0]

        raw_cfg = read_raw_config_dict(cfg.config_path)
        existing_targets = [
            dict(item)
            for item in (raw_cfg.get("targets") or [])
            if isinstance(item, dict)
        ]
        updated = False
        for idx, item in enumerate(existing_targets):
            if str(item.get("slug") or "").strip().lower() == slug:
                existing_targets[idx] = entry
                updated = True
                break
        if not updated:
            existing_targets.append(entry)
        raw_cfg["targets"] = existing_targets

        write_raw_config_dict(cfg.config_path, raw_cfg)
        reloaded = load_config(cfg.config_path)
        tdisc = discover_targets(reloaded)
    except (ConfigError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare target add error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "action": "updated" if updated else "added",
        "config_path": str(reloaded.config_path),
        "target": validated_target.to_dict(),
        "default_target": tdisc.default_target,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        verb = "Updated" if updated else "Added"
        print(f"{verb} target: {validated_target.slug} -> {validated_target.badge_display}")
        print(f"Config saved: {reloaded.config_path}")
    return 0


def cmd_target_remove(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        slug = (args.slug or "").strip().lower()
        if not slug:
            raise ConfigError("Target slug must be non-empty")

        if not cfg.config_path.is_file():
            raise ConfigError(f"Config file does not exist: {cfg.config_path}")

        raw_cfg = read_raw_config_dict(cfg.config_path)
        old_targets = [
            dict(item)
            for item in (raw_cfg.get("targets") or [])
            if isinstance(item, dict)
        ]
        new_targets = [
            item
            for item in old_targets
            if str(item.get("slug") or "").strip().lower() != slug
        ]

        old_bots = [
            dict(item)
            for item in (raw_cfg.get("bots") or [])
            if isinstance(item, dict)
        ]
        new_bots = [
            item
            for item in old_bots
            if str(item.get("slug") or "").strip().lower() != slug
        ]

        if len(new_targets) == len(old_targets) and len(new_bots) == len(old_bots):
            raise ConfigError(
                f"Target {slug!r} not found in {cfg.config_path} "
                "(auto-discovered Orca bots and built-in 'inbox' are not stored in config.toml)."
            )

        if new_targets:
            raw_cfg["targets"] = new_targets
        else:
            raw_cfg.pop("targets", None)

        if new_bots:
            raw_cfg["bots"] = new_bots
        else:
            raw_cfg.pop("bots", None)

        for def_key in ("default_target", "default_bot"):
            if str(raw_cfg.get(def_key) or "").strip().lower() == slug:
                raw_cfg.pop(def_key, None)

        write_raw_config_dict(cfg.config_path, raw_cfg)

        prefs = load_prefs(cfg.state_dir)
        if str(prefs.get("last_bot") or "").strip().lower() == slug:
            save_prefs(cfg.state_dir, last_bot="")

        reloaded = load_config(cfg.config_path)
        tdisc = discover_targets(reloaded)
    except (ConfigError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare target remove error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "removed": slug,
        "config_path": str(reloaded.config_path),
        "default_target": tdisc.default_target,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Removed target: {slug}")
        print(f"Default target: {tdisc.default_target}")
    return 0


def cmd_target_set_default(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        orca_override = Path(args.orca_bin) if args.orca_bin else None
        tdisc = discover_targets(cfg, orca_bin=orca_override)
        resolved = resolve_target(args.slug, tdisc)

        raw_cfg = read_raw_config_dict(cfg.config_path)
        raw_cfg["default_target"] = resolved.slug
        raw_cfg["default_bot"] = resolved.slug
        write_raw_config_dict(cfg.config_path, raw_cfg)
        save_prefs(cfg.state_dir, last_bot=resolved.slug)
    except (ConfigError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare target set-default error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "default_target": resolved.slug,
        "target": resolved.to_dict(),
        "config_path": str(cfg.config_path),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Default target set to: {resolved.slug} ({resolved.badge_display})")
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        eff_inbox = Path(args.inbox_root).expanduser() if args.inbox_root else cfg.inbox_dir
        eff_max_bytes = args.max_bytes if args.max_bytes is not None else cfg.max_total_bytes
        eff_max_files = args.max_files if args.max_files is not None else cfg.max_files
        eff_preview_chars = (
            args.preview_max_chars if args.preview_max_chars is not None else cfg.preview_max_chars
        )

        legacy_slug = legacy_staging_bot(args.inputs, cfg.legacy_extension_ids)
        # The old host asks unpack to remove its staging files on success.
        tdisc = None
        if legacy_slug:
            tdisc = discover_targets(cfg)
            resolve_legacy_bot(legacy_slug, cfg, tdisc)
        summary = unpack_shared_input(
            args.inputs,
            inbox_root=eff_inbox,
            max_total_bytes=eff_max_bytes,
            max_files=eff_max_files,
            preview_max_chars=eff_preview_chars,
            cleanup_source=args.cleanup_source,
            target_bot=legacy_slug,
        )
        try:
            disc = discover_bots(cfg)
            tdisc = tdisc or discover_targets(cfg)
            summary["bots"] = [b.to_dict() for b in disc.bots]
            summary["bots_source"] = disc.source
            summary["default_bot"] = disc.default_bot
            summary["targets"] = [t.to_dict() for t in tdisc.targets]
            summary["default_target"] = tdisc.default_target
            summary["bots_configured"] = True
        except ConfigError:
            summary["bots"] = []
            summary["bots_source"] = "error"
            summary["default_bot"] = ""
            summary["targets"] = []
            summary["default_target"] = "inbox"
            summary["bots_configured"] = False
        summary["state_dir"] = str(cfg.state_dir)
        summary["zero_popup"] = cfg.zero_popup
        summary["max_idle_hours"] = cfg.max_idle_hours
    except (ConfigError, UnpackSecurityError, FileNotFoundError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare unpack error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"Title:        {summary['title']}")
        print(f"Inbox dir:    {summary['inbox_dir']}")
        print(
            f"Transcripts:  {len(summary['transcript_files'])} file(s), "
            f"{summary['transcript_line_count']} line(s)"
        )
        print(f"WeChat URLs:  {len(summary['wechat_article_urls'])}")
        print(f"XHS URLs:     {len(summary.get('xiaohongshu_urls', []))}")
        print(f"Other URLs:   {len(summary['other_urls'])}")
        print(f"Attachments:  {len(summary['attachment_paths'])}")
    return 0


def cmd_dispatch(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        result = dispatch_to_orca(
            inbox_dir=Path(args.inbox_dir),
            bot=args.bot or "",
            note=args.note or "",
            new_chat=bool(args.new_chat),
            max_idle_hours=args.max_idle_hours,
            dry_run=args.dry_run,
            config=cfg,
            orca_bin=Path(args.orca_bin) if args.orca_bin else None,
            notify=not bool(args.no_notify),
        )
        if result["target_kind"] == "orca":
            result["bot_label"] = result["orca_bot_name"]
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare dispatch error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.dry_run:
        print(f"[DRY-RUN] Target:       {result['bot_display']} [{result.get('target_kind', 'orca')}]")
        print(f"[DRY-RUN] Mode:         {result['mode']}")
        print(f"[DRY-RUN] Handoff file: {result['handoff_path']}")
        if result.get("chat_id"):
            print(f"[DRY-RUN] Target chat:  {result['chat_id']}")
        if result.get("worktree_selector"):
            print(f"[DRY-RUN] Workspace:    {result['worktree_selector']} (agent={result['agent']})")
        print(f"[DRY-RUN] Command:      {result['command_str']}")
    else:
        tkind = result.get("target_kind")
        if tkind == "inbox":
            cp_state = "copied prompt to clipboard" if result.get("clipboard_copied") else "clipboard unavailable"
            print(f"Saved to {result['bot_display']} ({cp_state}): {result['subject']}")
        elif tkind == "command":
            print(f"Dispatched to {result['bot_display']} ({result['mode']}): {result['subject']}")
        elif result.get("mode") == "append":
            print(f"Appended to {result['bot_display']} chat {result['chat_id']}: {result['subject']}")
        else:
            print(f"Launched in {result['bot_display']} ({result['worktree_selector']}): {result['subject']}")
        print(f"Handoff file: {result['handoff_path']}")
        if result.get("orca_session_id"):
            print(f"Session ID:   {result['orca_session_id']}")
    return 0


def cmd_inbox_prune(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        eff_inbox = Path(args.inbox_dir).expanduser() if args.inbox_dir else cfg.inbox_dir
        forbidden_roots = (cfg.config_dir, cfg.state_dir)
        preview = prune_inbox_dir(
            eff_inbox,
            older_than=args.older_than,
            dry_run=True,
            forbidden_roots=forbidden_roots,
        )
    except (ConfigError, UnpackSecurityError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare inbox prune error: {exc}", file=sys.stderr)
        return 1

    if args.dry_run or preview["pruned_count"] == 0:
        result = dict(preview)
        result["dry_run"] = bool(args.dry_run)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            prefix = "[DRY-RUN] " if args.dry_run else ""
            if result["pruned_count"] == 0:
                print(
                    f"{prefix}Nothing to prune in {result['inbox_dir']} "
                    f"(scanned {result['scanned_count']} share dir(s), cutoff {result['older_than']})."
                )
            else:
                print(
                    f"{prefix}Would prune {result['pruned_count']} share dir(s) "
                    f"({result['reclaimed_size_human']}) older than {result['older_than']}:"
                )
                for p in result["pruned_dirs"]:
                    print(f"  - {p}")
        return 0

    if not args.yes:
        if not sys.stdin.isatty():
            msg = "Refusing non-interactive inbox prune without --yes (or pass --dry-run to preview)."
            if args.json:
                print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False), file=sys.stderr)
            else:
                print(f"wxshare inbox prune: {msg}", file=sys.stderr)
            return 1

        try:
            confirm = input(
                f"Prune {preview['pruned_count']} unpacked share director(ies) "
                f"({preview['reclaimed_size_human']}) older than {preview['older_than']} "
                f"from {preview['inbox_dir']}? [y/N]: "
            ).strip().lower()
        except EOFError:
            confirm = ""
        if confirm not in ("y", "yes"):
            print("Aborted.")
            return 1

    try:
        result = prune_inbox_dir(
            eff_inbox,
            older_than=args.older_than,
            dry_run=False,
            forbidden_roots=forbidden_roots,
        )
    except (UnpackSecurityError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare inbox prune error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"Pruned {result['pruned_count']} share dir(s) ({result['reclaimed_size_human']}) "
            f"older than {result['older_than']} from {result['inbox_dir']} "
            f"({result['kept_count']} kept)."
        )
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config or None)
        eff_inbox = Path(args.inbox_root).expanduser() if args.inbox_root else None
        result = intake_drop_dir(
            args.drop_dir or None,
            config=cfg,
            inbox_root=eff_inbox,
            dispatch=bool(args.dispatch),
            target=args.target or "",
            instruction=args.instruction or "",
            new_chat=bool(args.new_chat),
            keep_source=bool(args.keep_source),
            dry_run=bool(args.dry_run),
            notify=not bool(args.no_notify),
            orca_bin=Path(args.orca_bin) if args.orca_bin else None,
        )
    except (ConfigError, UnpackSecurityError, FileNotFoundError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"wxshare intake error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    if result["processed_count"] == 0 and result["error_count"] == 0:
        print(
            f"No new files to intake in {result['drop_dir']} "
            f"(skipped {result['skipped_count']} placeholder/hidden item(s))."
        )
        return 0

    for item in result["items"]:
        print(f"Unpacked:     {item['title']} -> {item['inbox_dir']}")
        print(f"Handoff file: {item['handoff_path']}")
        if item.get("dispatch"):
            dres = item["dispatch"]
            print(f"Dispatched:   {dres.get('bot_display')} ({dres.get('mode')})")

    for err in result["errors"]:
        print(f"Intake error ({err['name']}): {err['error']}", file=sys.stderr)

    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wxshare",
        description="Native macOS WeChat Share Extension unpacker & dynamic Orca multi-bot dispatcher.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser(
        "init",
        help="Create ~/.config/wxshare/config.toml (auto-detecting wxclaw bots.json or `orca bot list`).",
    )
    p_init.add_argument("--config", default="", help="Override config.toml path.")
    p_init.add_argument("--inbox-dir", default="", help="Inbox directory for unpacked WeChat shares.")
    p_init.add_argument("--bots-file", default="", help="Path to bots.json (or 'auto').")
    p_init.add_argument("--default-bot", default="", help="Default bot slug.")
    p_init.add_argument("--bundle-id-prefix", default="", help="Bundle ID prefix (default: io.wxshare).")
    p_init.add_argument("--display-name", default="", help="Share menu item title (default: Send to AI).")
    p_init.add_argument("-y", "--yes", "--non-interactive", dest="yes", action="store_true", help="Run non-interactively using defaults.")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.toml.")
    p_init.add_argument("--json", action="store_true", help="Emit JSON output.")

    # install (with install-app alias)
    p_inst = sub.add_parser(
        "install",
        aliases=["install-app"],
        help="Build, ad-hoc codesign, install OrcaWeChatShare.app + SendToOrca.appex, and register with pluginkit.",
    )
    p_inst.add_argument("--dest", default="", help="Destination .app path or parent directory.")
    p_inst.add_argument("--no-register", action="store_true", help="Build and sign without calling pluginkit or lsregister.")
    p_inst.add_argument("--display-name", default="", help="Override Share Extension menu display name.")
    p_inst.add_argument("--bundle-id-prefix", default="", help="Override bundle ID prefix (default: io.wxshare).")
    p_inst.add_argument("--sign-identity", default="", help="Codesign identity (default: '-' ad-hoc).")
    p_inst.add_argument("--force", action="store_true", help="Overwrite destination even if bundle ID differs.")
    p_inst.add_argument("--config", default="", help="Override config.toml path.")
    p_inst.add_argument("--json", action="store_true", help="Emit JSON output.")

    # doctor (with status alias)
    p_doc = sub.add_parser(
        "doctor",
        aliases=["status"],
        help="Check macOS version, Xcode CLT, Orca CLI, discovered bots, .appex registration, and inbox permissions.",
    )
    p_doc.add_argument("--app-path", default="", help="Override installed .app path to inspect.")
    p_doc.add_argument("--inbox-root", default="", help="Override inbox directory to inspect.")
    p_doc.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_doc.add_argument("--config", default="", help="Override config.toml path.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON report.")

    # update
    p_upd = sub.add_parser(
        "update",
        help="Check for updates or upgrade wxshare (git pull --ff-only / uv tool install --force) and sync Share Extension.",
    )
    p_upd.add_argument("--check", action="store_true", help="Query GitHub for latest release/commit without modifying anything.")
    p_upd.add_argument("--ref", default="", help="Optional git tag or branch to check/install (e.g. v0.2.0 or main).")
    p_upd.add_argument("--no-post", action="store_true", help="Skip post-update Share Extension rebuild and doctor check.")
    p_upd.add_argument("--config", default="", help="Override config.toml path (read-only).")
    p_upd.add_argument("--json", action="store_true", help="Emit JSON output.")

    # uninstall
    p_uninst = sub.add_parser(
        "uninstall",
        help="Unregister SendToOrca.appex, safely remove OrcaWeChatShare.app, and optionally purge config/state.",
    )
    p_uninst.add_argument("--app-path", default="", help="Override .app bundle path to remove.")
    p_uninst.add_argument("--purge-data", action="store_true", help="Also remove ~/.config/wxshare and ~/.local/share/wxshare.")
    p_uninst.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt.")
    p_uninst.add_argument("--dry-run", action="store_true", help="Preview paths to remove without modifying system state.")
    p_uninst.add_argument("--config", default="", help="Override config.toml path.")
    p_uninst.add_argument("--json", action="store_true", help="Emit JSON output.")

    # target (multi-agent target management)
    p_target = sub.add_parser(
        "target",
        help="List, add, remove, or set default multi-agent share targets (Orca, CLI agents, or clipboard inbox).",
    )
    target_sub = p_target.add_subparsers(dest="target_cmd", required=True)

    p_tlist = target_sub.add_parser(
        "list",
        help="List all configured and auto-discovered targets (`orca`, `command`, `inbox`).",
    )
    p_tlist.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_tlist.add_argument("--config", default="", help="Override config.toml path.")
    p_tlist.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_tadd = target_sub.add_parser(
        "add",
        help="Add or update a share target in config.toml (`orca`, `command`, or `inbox`).",
    )
    p_tadd.add_argument("slug", help="Unique target slug (e.g. claude, codex, assistant, inbox).")
    p_tadd.add_argument("--kind", choices=VALID_TARGET_KINDS, default="", help="Target kind: orca, command, or inbox.")
    p_tadd.add_argument("--display", default="", help="Display label shown in the macOS Share picker.")
    p_tadd.add_argument(
        "--preset",
        choices=tuple(sorted(COMMAND_PRESETS)),
        default="",
        help="Built-in CLI agent preset for --kind command (claude, codex, gemini, agy, opencode).",
    )
    p_tadd.add_argument("--orca-bot", default="", help="Orca bot name or `bot:<name>` for --kind orca.")
    p_tadd.add_argument(
        "--mode",
        choices=VALID_COMMAND_MODES,
        default="",
        help="Execution mode for --kind command: terminal (default) or background.",
    )
    p_tadd.add_argument("--cwd", default="", help="Optional working directory for --kind command.")
    p_tadd.add_argument("--config", default="", help="Override config.toml path.")
    p_tadd.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_tadd.add_argument("argv", nargs="*", help="Optional explicit command argv (pass after `--`).")

    p_trem = target_sub.add_parser(
        "remove",
        help="Remove a configured target slug from config.toml.",
    )
    p_trem.add_argument("slug", help="Target slug to remove from config.toml.")
    p_trem.add_argument("--config", default="", help="Override config.toml path.")
    p_trem.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_tdef = target_sub.add_parser(
        "set-default",
        help="Set the default share target slug (updates config.toml and prefs.json).",
    )
    p_tdef.add_argument("slug", help="Target slug to set as default.")
    p_tdef.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_tdef.add_argument("--config", default="", help="Override config.toml path.")
    p_tdef.add_argument("--json", action="store_true", help="Emit JSON output.")

    # bots (backward-compatible alias)
    p_bots = sub.add_parser(
        "bots",
        help="List dynamically discovered Orca bots and unified targets (backward-compatible alias).",
    )
    p_bots.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_bots.add_argument("--config", default="", help="Override config.toml path.")
    p_bots.add_argument("--json", action="store_true", help="Emit JSON output.")

    # inbox (lifecycle & privacy hygiene)
    p_inbox = sub.add_parser(
        "inbox",
        help="Manage unpacked share bundles inside inbox_dir (e.g. `wxshare inbox prune`).",
    )
    inbox_sub = p_inbox.add_subparsers(dest="inbox_cmd", required=True)
    p_prune = inbox_sub.add_parser(
        "prune",
        help="Safely remove unpacked share directories inside inbox_dir older than a retention threshold.",
    )
    p_prune.add_argument(
        "--older-than",
        default="30d",
        help="Retention threshold supporting <N>d or <N>h (default: 30d).",
    )
    p_prune.add_argument("--inbox-dir", default="", help="Override inbox_dir path.")
    p_prune.add_argument("--dry-run", action="store_true", help="Preview directories to prune without deleting.")
    p_prune.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt.")
    p_prune.add_argument("--config", default="", help="Override config.toml path.")
    p_prune.add_argument("--json", action="store_true", help="Emit JSON output.")

    # intake (mobile cloud / iCloud drop folder intake)
    p_intake = sub.add_parser(
        "intake",
        help="Unpack mobile exported chat .zip/files from an iCloud/cloud-sync drop folder into inbox_dir.",
    )
    p_intake.add_argument(
        "drop_dir",
        nargs="?",
        default="",
        help="Drop folder path (defaults to `drop_dir` in config.toml or WXSHARE_DROP_DIR).",
    )
    p_intake.add_argument(
        "--dispatch",
        action="store_true",
        help="Also dispatch each newly unpacked bundle via `wxshare dispatch`.",
    )
    p_intake.add_argument(
        "--target",
        "--bot",
        dest="target",
        default="",
        help="Target slug, display name, or `bot:<name>` when `--dispatch` is enabled.",
    )
    p_intake.add_argument(
        "--instruction",
        "--note",
        dest="instruction",
        default="",
        help="Optional instruction written into _handoff.md (and dispatched when --dispatch is enabled).",
    )
    p_intake.add_argument(
        "--new-chat",
        action="store_true",
        help="Force launching a new Orca work sub-chat when `--dispatch` is enabled.",
    )
    p_intake.add_argument(
        "--keep-source",
        action="store_true",
        help="Keep source .zip/file in drop_dir instead of moving it into <bundle>/_source/.",
    )
    p_intake.add_argument("--inbox-root", default="", help="Override root inbox directory.")
    p_intake.add_argument("--no-notify", action="store_true", help="Suppress standalone macOS notification for inbox target.")
    p_intake.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_intake.add_argument("--dry-run", action="store_true", help="Pass --dry-run to dispatch when --dispatch is enabled.")
    p_intake.add_argument("--config", default="", help="Override config.toml path.")
    p_intake.add_argument("--json", action="store_true", help="Emit JSON output.")

    # unpack
    p_unpack = sub.add_parser(
        "unpack",
        help="Safely unpack shared ZIP/file(s) into inbox_dir and output structured summary.",
    )
    p_unpack.add_argument("inputs", nargs="+", help="Path(s) to shared .zip, .url, .webloc, .txt, or attachment(s).")
    p_unpack.add_argument("--inbox-root", default="", help="Override root inbox directory.")
    p_unpack.add_argument("--max-bytes", type=int, default=None, help="Max uncompressed total bytes.")
    p_unpack.add_argument("--max-files", type=int, default=None, help="Max extracted file count.")
    p_unpack.add_argument("--preview-max-chars", type=int, default=None, help="Preview char cap.")
    p_unpack.add_argument("--cleanup-source", action="store_true", help="Delete staging temp input file(s) after unpack.")
    p_unpack.add_argument("--config", default="", help="Override config.toml path.")
    p_unpack.add_argument("--json", action="store_true", help="Emit JSON summary.")

    # dispatch
    p_disp = sub.add_parser(
        "dispatch",
        help="Generate hardened _handoff.md and dispatch to an Orca bot, CLI agent, or clipboard inbox.",
    )
    p_disp.add_argument("--inbox-dir", required=True, help="Unpacked mac_share_* inbox directory.")
    p_disp.add_argument("--bot", "--target", dest="bot", default="", help="Target slug, display name, or `bot:<name>`.")
    p_disp.add_argument("--note", default="", help="Optional instruction from user.")
    p_disp.add_argument(
        "--new-chat",
        action="store_true",
        help="Force launching a new Orca work sub-chat instead of reusing the latest active non-Home sub-chat.",
    )
    p_disp.add_argument(
        "--max-idle-hours",
        type=float,
        default=None,
        help=(
            f"Max idle age in hours for reusing latest active non-Home work sub-chat "
            f"(default: config.toml max_idle_hours or {DEFAULT_MAX_IDLE_HOURS})."
        ),
    )
    p_disp.add_argument("--no-notify", action="store_true", help="Suppress standalone macOS notification for inbox target.")
    p_disp.add_argument("--orca-bin", default="", help="Override path to orca CLI.")
    p_disp.add_argument("--config", default="", help="Override config.toml path.")
    p_disp.add_argument("--dry-run", action="store_true", help="Write _handoff.md and print command without executing.")
    p_disp.add_argument("--json", action="store_true", help="Emit JSON result.")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    extra_cmd_argv: list[str] = []
    if len(raw_argv) >= 2 and raw_argv[0] == "target" and "add" in raw_argv and "--" in raw_argv:
        dd_idx = raw_argv.index("--")
        extra_cmd_argv = raw_argv[dd_idx + 1 :]
        raw_argv = raw_argv[:dd_idx]

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd in ("install", "install-app"):
        return cmd_install(args)
    if args.cmd in ("doctor", "status"):
        return cmd_doctor(args)
    if args.cmd == "update":
        return cmd_update(args)
    if args.cmd == "uninstall":
        return cmd_uninstall(args)
    if args.cmd == "target":
        if args.target_cmd == "list":
            return cmd_target_list(args)
        if args.target_cmd == "add":
            return cmd_target_add(args, extra_cmd_argv)
        if args.target_cmd == "remove":
            return cmd_target_remove(args)
        if args.target_cmd == "set-default":
            return cmd_target_set_default(args)
        return 2
    if args.cmd == "bots":
        return cmd_bots(args)
    if args.cmd == "inbox":
        if args.inbox_cmd == "prune":
            return cmd_inbox_prune(args)
        return 2
    if args.cmd == "intake":
        return cmd_intake(args)
    if args.cmd == "unpack":
        return cmd_unpack(args)
    if args.cmd == "dispatch":
        return cmd_dispatch(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
