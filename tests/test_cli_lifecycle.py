"""Lifecycle CLI tests for `init`, `bots`, `unpack`, `dispatch --dry-run`, `doctor`, and `uninstall`."""

from __future__ import annotations

import json
import os
import plistlib
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from wxshare.cli import main
from wxshare.config import load_config
from wxshare.doctor import collect_doctor_report, parse_pluginkit_output
from wxshare.installer import (
    InstallerSafetyError,
    normalize_dest_app_path,
    render_host_info_plist_bytes,
    uninstall_app,
)


def test_cli_init_bots_unpack_and_dispatch_dry_run(tmp_path: Path, monkeypatch, capsys) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("WXSHARE_CONFIG_DIR", str(fake_home / ".config" / "wxshare"))
    monkeypatch.setenv("WXSHARE_STATE_DIR", str(fake_home / ".local" / "share" / "wxshare"))

    # Prepare shared wxclaw bots.json
    wxclaw_dir = fake_home / ".config" / "wxclaw"
    wxclaw_dir.mkdir(parents=True)
    (wxclaw_dir / "bots.json").write_text(
        json.dumps(
            {
                "bots": {
                    "assistant": {"display": "Assistant", "orca_target": "bot:assistant"},
                    "work": {"display": "Work", "orca_target": "bot:work-assistant"},
                }
            }
        ),
        encoding="utf-8",
    )

    rc_init = main(["init", "--yes", "--default-bot", "work", "--json"])
    assert rc_init == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["config_created"] is True
    assert init_out["bots_source"] == "wxclaw_auto"
    assert init_out["default_bot"] == "work"

    cfg_path = Path(init_out["config_path"])
    assert cfg_path.is_file()
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(init_out["inbox_dir"]).stat().st_mode) == 0o700

    # Re-running `init --yes` without `--force` preserves existing config
    rc_init_again = main(["init", "--yes", "--json"])
    assert rc_init_again == 0
    init_again_out = json.loads(capsys.readouterr().out)
    assert init_again_out["config_created"] is False

    # `wxshare bots --json`
    rc_bots = main(["bots", "--json"])
    assert rc_bots == 0
    bots_out = json.loads(capsys.readouterr().out)
    assert [b["slug"] for b in bots_out["bots"]] == ["assistant", "work"]
    assert bots_out["zero_popup"] is True
    assert bots_out["max_idle_hours"] == 6.0
    assert bots_out["bots_configured"] is True

    # `wxshare unpack` + `wxshare dispatch --dry-run`
    sample = tmp_path / "wxshare-99887766__Meeting_Notes.txt"
    sample.write_text(
        "Team lead: review https://mp.weixin.qq.com/s/CliTest999\n",
        encoding="utf-8",
    )
    rc_unpack = main(["unpack", str(sample), "--json"])
    assert rc_unpack == 0
    unpack_out = json.loads(capsys.readouterr().out)
    assert unpack_out["wechat_article_urls"] == ["https://mp.weixin.qq.com/s/CliTest999"]
    assert unpack_out["default_bot"] == "work"
    assert unpack_out["zero_popup"] is True
    assert unpack_out["bots_configured"] is True
    assert len(unpack_out["bots"]) == 2

    rc_disp = main(
        [
            "dispatch",
            "--inbox-dir",
            unpack_out["inbox_dir"],
            "--note",
            "Extract action items",
            "--new-chat",
            "--max-idle-hours",
            "3.5",
            "--orca-bin",
            str(tmp_path / "nonexistent_orca"),
            "--dry-run",
            "--json",
        ]
    )
    assert rc_disp == 0
    disp_out = json.loads(capsys.readouterr().out)
    assert disp_out["dry_run"] is True
    assert disp_out["mode"] == "launch"
    assert disp_out["new_chat_requested"] is True
    assert disp_out["max_idle_hours"] == 3.5
    assert disp_out["bot_slug"] == "work"
    assert disp_out["bot_target"] == "bot:work-assistant"
    assert Path(disp_out["handoff_path"]).is_file()

    # Fresh unconfigured home (no bots.json, no orca bots, no default_bot) reports `bots_configured: false`
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.setenv("WXSHARE_CONFIG_DIR", str(empty_home / ".config" / "wxshare"))
    monkeypatch.setenv("WXSHARE_STATE_DIR", str(empty_home / ".local" / "share" / "wxshare"))
    monkeypatch.setenv("WXSHARE_ORCA_BIN", str(tmp_path / "nonexistent_orca"))
    rc_empty_bots = main(["bots", "--json"])
    assert rc_empty_bots == 0
    empty_bots_out = json.loads(capsys.readouterr().out)
    assert empty_bots_out["source"] == "fallback_default"
    assert empty_bots_out["bots_configured"] is False
    assert empty_bots_out["zero_popup"] is True


def test_doctor_report_and_parse_pluginkit_output(tmp_path: Path) -> None:
    pk_text = (
        "+    io.wxshare.host.SendToOrca(0.1.0)\t11111111-2222-3333-4444-555555555555\t"
        "2026-12-04 10:20:00 +0000\t/Applications/OrcaWeChatShare.app/Contents/PlugIns/SendToOrca.appex\n"
    )
    parsed = parse_pluginkit_output(pk_text)
    assert parsed["io.wxshare.host.SendToOrca"]["enabled"] is True

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_app = tmp_path / "OrcaWeChatShare.app"
    (fake_app / "Contents" / "PlugIns" / "SendToOrca.appex").mkdir(parents=True)
    (fake_app / "Contents" / "Info.plist").write_bytes(
        render_host_info_plist_bytes(
            host_bundle_id="io.wxshare.host",
            wxshare_cli_path="/usr/local/bin/wxshare",
        )
    )
    fake_orca = tmp_path / "orca"
    fake_orca.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_orca, 0o755)

    cfg = load_config(
        environ={
            "WXSHARE_APP_INSTALL_PATH": str(fake_app),
            "WXSHARE_ORCA_BIN": str(fake_orca),
            "WXSHARE_INBOX_DIR": str(tmp_path / "inbox"),
        },
        home=fake_home,
    )
    cfg.inbox_dir.mkdir(parents=True)
    os.chmod(cfg.inbox_dir, 0o700)

    def fake_runner(cmd, **kwargs):
        if "codesign" in cmd[0]:
            return SimpleNamespace(returncode=0, stdout="", stderr="verified")
        if "pluginkit" in cmd[0]:
            return SimpleNamespace(returncode=0, stdout=pk_text, stderr="")
        if cmd[1:3] == ["bot", "list"]:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"ok": True, "result": {"bots": [{"name": "assistant"}]}}),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    report = collect_doctor_report(config=cfg, home=fake_home, runner=fake_runner)
    assert report["healthy"] is True
    assert report["app_bundle"]["bundle_id_ok"] is True
    assert report["extension"]["enabled"] is True
    assert report["inbox_dir"]["ok"] is True

    # World-writable inbox_dir fails doctor permission check
    os.chmod(cfg.inbox_dir, 0o777)
    bad_report = collect_doctor_report(config=cfg, home=fake_home, runner=fake_runner)
    assert bad_report["inbox_dir"]["permissions_ok"] is False
    assert bad_report["healthy"] is False


def test_uninstall_bundle_id_guard_dry_run_and_purge_data(tmp_path: Path) -> None:
    assert normalize_dest_app_path(tmp_path / "out") == tmp_path / "out" / "OrcaWeChatShare.app"
    assert normalize_dest_app_path(tmp_path / "Custom.app") == tmp_path / "Custom.app"

    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "wxshare"
    state_dir = fake_home / ".local" / "share" / "wxshare"
    shared_wxclaw_inbox = fake_home / ".local" / "share" / "wxclaw" / "inbox"
    cfg_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    shared_wxclaw_inbox.mkdir(parents=True)

    cfg_file = cfg_dir / "config.toml"
    cfg_file.write_text(
        f'inbox_dir = "{shared_wxclaw_inbox}"\n',
        encoding="utf-8",
    )

    # 1. Foreign bundle ID is strictly protected against accidental deletion
    foreign_app = tmp_path / "ForeignApp.app"
    (foreign_app / "Contents").mkdir(parents=True)
    (foreign_app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.othervendor.unrelated"}, fmt=plistlib.FMT_XML)
    )
    cfg = load_config(
        cfg_file,
        environ={"WXSHARE_APP_INSTALL_PATH": str(foreign_app)},
        home=fake_home,
    )
    with pytest.raises(InstallerSafetyError, match="bundle ID"):
        uninstall_app(config=cfg, home=fake_home)
    assert foreign_app.is_dir()

    # 2. Matching bundle ID: dry-run leaves everything intact, live run removes .app + config + state
    #    while preserving shared external `wxclaw` inbox!
    valid_app = tmp_path / "OrcaWeChatShare.app"
    (valid_app / "Contents" / "PlugIns" / "SendToOrca.appex").mkdir(parents=True)
    (valid_app / "Contents" / "Info.plist").write_bytes(
        render_host_info_plist_bytes(
            host_bundle_id="io.wxshare.host",
            wxshare_cli_path="/usr/local/bin/wxshare",
        )
    )
    cfg_valid = load_config(
        cfg_file,
        environ={"WXSHARE_APP_INSTALL_PATH": str(valid_app)},
        home=fake_home,
    )

    unreg_calls: list[list[str]] = []

    def fake_pk_runner(cmd, **kwargs):
        unreg_calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    dry = uninstall_app(
        config=cfg_valid,
        purge_data=True,
        dry_run=True,
        home=fake_home,
        runner=fake_pk_runner,
    )
    assert dry["dry_run"] is True
    assert valid_app.is_dir()
    assert cfg_dir.is_dir()
    assert unreg_calls == []

    real = uninstall_app(
        config=cfg_valid,
        purge_data=True,
        dry_run=False,
        home=fake_home,
        runner=fake_pk_runner,
    )
    assert real["ok"] is True
    assert real["unregistered"] is True
    assert real["cli_uninstall_hint"] == "uv tool uninstall wxshare"
    assert not valid_app.exists()
    assert not cfg_dir.exists()
    assert not state_dir.exists()
    # External shared wxclaw inbox MUST remain untouched!
    assert shared_wxclaw_inbox.is_dir()
    assert real["preserved_external_inbox"] == str(shared_wxclaw_inbox)
