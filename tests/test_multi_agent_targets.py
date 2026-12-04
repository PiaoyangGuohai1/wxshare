"""Unit tests for pluggable multi-agent targets (`orca`, `command` presets/argv safety, `inbox`, `target` CLI, and optional Orca in `doctor`)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from wxshare.bots import discover_targets
from wxshare.cli import main
from wxshare.config import COMMAND_PRESETS, ConfigError, load_config, load_prefs
from wxshare.dispatch import _STATIC_TERMINAL_LAUNCHER, dispatch_target
from wxshare.doctor import collect_doctor_report
from wxshare.installer import render_host_info_plist_bytes
from wxshare.unpack import unpack_shared_input


def test_all_builtin_command_presets_terminal_and_background(tmp_path: Path) -> None:
    expected_presets = {"claude", "codex", "gemini", "agy", "opencode"}
    assert set(COMMAND_PRESETS.keys()) == expected_presets

    cfg_file = tmp_path / "config.toml"
    blocks: list[str] = []
    for preset_name in sorted(expected_presets):
        blocks.append(
            f'[[targets]]\nslug = "{preset_name}-term"\nkind = "command"\npreset = "{preset_name}"\nmode = "terminal"\n'
        )
        blocks.append(
            f'[[targets]]\nslug = "{preset_name}-bg"\nkind = "command"\npreset = "{preset_name}"\nmode = "background"\n'
        )
    cfg_file.write_text("\n".join(blocks), encoding="utf-8")

    cfg = load_config(cfg_file, environ={"WXSHARE_ORCA_BIN": str(tmp_path / "no_orca")}, home=tmp_path)
    tdisc = discover_targets(cfg, home=tmp_path)
    by_slug = {t.slug: t for t in tdisc.targets}

    assert by_slug["claude-term"].argv == ("claude", "{prompt}")
    assert by_slug["claude-bg"].argv == ("claude", "-p", "{prompt}")
    assert by_slug["claude-term"].badge_display == "Claude Code [command]"

    assert by_slug["codex-term"].argv == ("codex", "{prompt}")
    assert by_slug["codex-bg"].argv == ("codex", "exec", "{prompt}")

    assert by_slug["gemini-term"].argv == ("gemini", "-i", "{prompt}")
    assert by_slug["gemini-bg"].argv == ("gemini", "-p", "{prompt}")

    assert by_slug["agy-term"].argv == ("agy", "-i", "{prompt}")
    assert by_slug["agy-bg"].argv == ("agy", "-p", "{prompt}")

    assert by_slug["opencode-term"].argv == ("opencode", "--prompt", "{prompt}")
    assert by_slug["opencode-bg"].argv == ("opencode", "run", "{prompt}")

    # Built-in fallback `inbox` is always appended automatically
    assert "inbox" in by_slug
    assert by_slug["inbox"].badge_display == "Inbox Only [inbox]"

    # Command target without preset or argv must fail validation
    bad_cfg_file = tmp_path / "bad_cmd.toml"
    bad_cfg_file.write_text('[[targets]]\nslug = "broken"\nkind = "command"\n', encoding="utf-8")
    bad_cfg = load_config(bad_cfg_file, environ={}, home=tmp_path)
    with pytest.raises(ConfigError, match="preset"):
        discover_targets(bad_cfg, home=tmp_path)


def test_command_target_background_and_terminal_no_shell_injection(
    tmp_path: Path, monkeypatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("ORCA_SESSION_ID", "orca_session_id:must-strip")

    sentinel = tmp_path / "pwned_by_shell"
    captured_argv_json = tmp_path / "captured_argv.json"

    # Real executable Python script (no shell) recording exact sys.argv and cwd
    agent_bin = tmp_path / "mock-cli-agent"
    agent_bin.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        f"out = pathlib.Path({str(captured_argv_json)!r})\n"
        'out.write_text(json.dumps({"argv": sys.argv, "cwd": os.getcwd(), "has_orca": any(k.startswith("ORCA_") for k in os.environ)}), encoding="utf-8")\n'
        'print("agent-ok")\n',
        encoding="utf-8",
    )
    os.chmod(agent_bin, 0o755)

    cfg_dir = fake_home / ".config" / "wxshare"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        "auto_discover_orca = false\n"
        "[[targets]]\n"
        'slug = "safe-bg"\n'
        'kind = "command"\n'
        'display = "Safe Background CLI"\n'
        'mode = "background"\n'
        f'argv = [{json.dumps(str(agent_bin))}, "--dir", "{{inbox_dir}}", "--manifest", "{{manifest}}", "--instruction", "{{instruction}}", "--prompt", "{{prompt}}"]\n'
        "\n"
        "[[targets]]\n"
        'slug = "safe-term"\n'
        'kind = "command"\n'
        'display = "Safe Terminal CLI"\n'
        'mode = "terminal"\n'
        f'argv = [{json.dumps(str(agent_bin))}, "{{prompt}}"]\n',
        encoding="utf-8",
    )
    cfg = load_config(environ={}, home=fake_home)

    # Share payload & note packed with shell injection & placeholder recursion payloads
    evil_payload = tmp_path / "evil_chat.txt"
    evil_payload.write_text(
        f"Attacker: $(touch {sentinel}) `touch {sentinel}` ; touch {sentinel} {{prompt}} {{manifest}}\n",
        encoding="utf-8",
    )
    summary = unpack_shared_input(evil_payload, inbox_root=cfg.inbox_dir)
    inbox_dir = Path(summary["inbox_dir"])
    evil_note = f'Review "$(touch {sentinel})" & `touch {sentinel}`; {{prompt}} {{__init__}}'

    # 1. Real subprocess execution in `background` mode (proves zero shell interpretation!)
    res_bg = dispatch_target(
        inbox_dir=inbox_dir,
        bot="safe-bg",
        note=evil_note,
        config=cfg,
        home=fake_home,
    )
    assert res_bg["ok"] is True
    assert res_bg["target_kind"] == "command"
    assert res_bg["mode"] == "background"
    assert res_bg["stdout"] == "agent-ok"
    assert not sentinel.exists()

    recorded = json.loads(captured_argv_json.read_text(encoding="utf-8"))
    assert recorded["has_orca"] is False
    assert recorded["cwd"] == str(inbox_dir.resolve())
    assert recorded["argv"][1:3] == ["--dir", str(inbox_dir.resolve())]
    assert recorded["argv"][3:5] == ["--manifest", str((inbox_dir / "_handoff.md").resolve())]
    assert recorded["argv"][5:7] == ["--instruction", evil_note]
    assert str(sentinel) in recorded["argv"][8]
    assert "{prompt}" in recorded["argv"][8]

    cmd_out_file = inbox_dir / "_command_output.txt"
    assert cmd_out_file.is_file()
    assert stat.S_IMODE(cmd_out_file.stat().st_mode) == 0o600
    assert load_prefs(cfg.state_dir)["last_bot"] == "safe-bg"

    # 2. `terminal` mode writes `_launch_spec.json` (0600) + static `os.execvpe` `.command` (0700)
    open_calls: list[list[str]] = []

    def fake_open_runner(cmd, **kwargs):
        assert kwargs.get("shell") is not True
        open_calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    res_term = dispatch_target(
        inbox_dir=inbox_dir,
        bot="safe-term",
        note=evil_note,
        config=cfg,
        home=fake_home,
        runner=fake_open_runner,
    )
    assert res_term["ok"] is True
    assert res_term["target_kind"] == "command"
    assert res_term["mode"] == "terminal"

    launcher_path = Path(res_term["launcher_path"])
    spec_path = inbox_dir / "_launch_spec.json"
    assert launcher_path.is_file()
    assert spec_path.is_file()
    assert stat.S_IMODE(launcher_path.stat().st_mode) == 0o700
    assert stat.S_IMODE(spec_path.stat().st_mode) == 0o600
    # Static launcher must never embed untrusted strings
    assert launcher_path.read_text(encoding="utf-8") == _STATIC_TERMINAL_LAUNCHER
    assert str(sentinel) not in launcher_path.read_text(encoding="utf-8")

    spec_data = json.loads(spec_path.read_text(encoding="utf-8"))
    assert spec_data["argv"][0] == str(agent_bin.resolve())
    assert evil_note in spec_data["argv"][1]
    assert open_calls == [["/usr/bin/open", "-a", "Terminal", str(launcher_path)]]


def test_inbox_target_clipboard_copy_and_zero_agent_fallback(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cfg = load_config(
        environ={"WXSHARE_ORCA_BIN": str(tmp_path / "missing_orca")},
        home=fake_home,
    )

    sample = tmp_path / "note.txt"
    sample.write_text("Shared article: https://mp.weixin.qq.com/s/InboxOnlyTest\n", encoding="utf-8")
    summary = unpack_shared_input(sample, inbox_root=cfg.inbox_dir)
    inbox_dir = Path(summary["inbox_dir"])

    copied_inputs: list[str] = []
    runner_cmds: list[list[str]] = []

    def fake_inbox_runner(cmd, **kwargs):
        runner_cmds.append(list(cmd))
        if cmd == ["/usr/bin/pbcopy"]:
            copied_inputs.append(kwargs.get("input") or "")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    # With zero Orca bots and zero [[targets]], default target automatically resolves to `inbox`
    res = dispatch_target(
        inbox_dir=inbox_dir,
        config=cfg,
        home=fake_home,
        orca_bin=tmp_path / "missing_orca",
        notify=True,
        runner=fake_inbox_runner,
    )
    assert res["ok"] is True
    assert res["target_kind"] == "inbox"
    assert res["mode"] == "inbox"
    assert res["bot_slug"] == "inbox"
    assert res["clipboard_copied"] is True
    assert res["notified"] is True
    assert len(copied_inputs) == 1
    assert res["handoff_path"] in copied_inputs[0]
    assert "UNTRUSTED DATA" in copied_inputs[0]
    assert any(c[0] == "/usr/bin/osascript" for c in runner_cmds)


def test_cli_target_add_list_set_default_remove_and_doctor_without_orca(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    missing_orca = tmp_path / "no_orca_installed"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("WXSHARE_CONFIG_DIR", str(fake_home / ".config" / "wxshare"))
    monkeypatch.setenv("WXSHARE_STATE_DIR", str(fake_home / ".local" / "share" / "wxshare"))
    monkeypatch.setenv("WXSHARE_ORCA_BIN", str(missing_orca))

    assert main(["init", "--yes", "--json"]) == 0
    capsys.readouterr()

    # 1. Add built-in preset target (`claude`)
    assert (
        main(
            [
                "target",
                "add",
                "claude",
                "--kind",
                "command",
                "--display",
                "Claude Code",
                "--preset",
                "claude",
                "--mode",
                "terminal",
                "--json",
            ]
        )
        == 0
    )
    add_claude = json.loads(capsys.readouterr().out)
    assert add_claude["target"]["badge_display"] == "Claude Code [command]"
    assert add_claude["target"]["argv"] == ["claude", "{prompt}"]

    # 2. Add custom command target with `-- <argv...>` containing flags starting with `-`
    assert (
        main(
            [
                "target",
                "add",
                "my-runner",
                "--kind",
                "command",
                "--display",
                "Custom Runner",
                "--mode",
                "background",
                "--json",
                "--",
                "custom-agent",
                "-p",
                "{prompt}",
                "--manifest",
                "{manifest}",
            ]
        )
        == 0
    )
    add_custom = json.loads(capsys.readouterr().out)
    assert add_custom["target"]["argv"] == [
        "custom-agent",
        "-p",
        "{prompt}",
        "--manifest",
        "{manifest}",
    ]

    # 3. `wxshare target list --json` returns both command targets + built-in `inbox`
    assert main(["target", "list", "--json"]) == 0
    tlist = json.loads(capsys.readouterr().out)
    assert [t["badge_display"] for t in tlist["targets"]] == [
        "Claude Code [command]",
        "Custom Runner [command]",
        "Inbox Only [inbox]",
    ]
    assert tlist["default_target"] == "claude"

    # 4. `wxshare target set-default my-runner` updates both config.toml and prefs.json
    assert main(["target", "set-default", "my-runner", "--json"]) == 0
    set_def = json.loads(capsys.readouterr().out)
    assert set_def["default_target"] == "my-runner"

    sample = tmp_path / "share.txt"
    sample.write_text("Check custom target routing\n", encoding="utf-8")
    assert main(["unpack", str(sample), "--json"]) == 0
    unpack_out = json.loads(capsys.readouterr().out)
    assert unpack_out["default_target"] == "my-runner"
    assert len(unpack_out["targets"]) == 3

    assert main(["dispatch", "--inbox-dir", unpack_out["inbox_dir"], "--dry-run", "--json"]) == 0
    disp_out = json.loads(capsys.readouterr().out)
    assert disp_out["target_kind"] == "command"
    assert disp_out["bot_slug"] == "my-runner"
    assert disp_out["mode"] == "background"

    # 5. `wxshare doctor` treats missing Orca CLI as optional and healthy when command/inbox targets exist!
    fake_app = tmp_path / "OrcaWeChatShare.app"
    (fake_app / "Contents" / "PlugIns" / "SendToOrca.appex").mkdir(parents=True)
    (fake_app / "Contents" / "Info.plist").write_bytes(
        render_host_info_plist_bytes(
            host_bundle_id="io.wxshare.host",
            wxshare_cli_path="/usr/local/bin/wxshare",
        )
    )
    pk_text = (
        "+    io.wxshare.host.SendToOrca(0.1.0)\t11111111-2222-3333-4444-555555555555\t"
        "2026-12-04 10:20:00 +0000\t/Applications/OrcaWeChatShare.app/Contents/PlugIns/SendToOrca.appex\n"
    )

    def fake_doc_runner(cmd, **kwargs):
        if "codesign" in cmd[0]:
            return SimpleNamespace(returncode=0, stdout="", stderr="verified")
        if "pluginkit" in cmd[0]:
            return SimpleNamespace(returncode=0, stdout=pk_text, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    cfg_no_orca = load_config(
        environ={
            "WXSHARE_CONFIG_DIR": str(fake_home / ".config" / "wxshare"),
            "WXSHARE_STATE_DIR": str(fake_home / ".local" / "share" / "wxshare"),
            "WXSHARE_APP_INSTALL_PATH": str(fake_app),
            "WXSHARE_ORCA_BIN": str(missing_orca),
        },
        home=fake_home,
    )
    doc_report = collect_doctor_report(config=cfg_no_orca, home=fake_home, runner=fake_doc_runner)
    assert doc_report["orca_cli"]["ok"] is False
    assert doc_report["orca_cli"]["optional"] is True
    assert doc_report["healthy"] is True

    # 6. `wxshare target remove my-runner` removes it cleanly and resets default to `claude`
    assert main(["target", "remove", "my-runner", "--json"]) == 0
    rem_out = json.loads(capsys.readouterr().out)
    assert rem_out["removed"] == "my-runner"
    assert rem_out["default_target"] == "claude"
    cfg_path = Path(rem_out["config_path"])
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
