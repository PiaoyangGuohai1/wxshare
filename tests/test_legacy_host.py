"""Offline contract for hosts with one Share Extension per Orca bot."""

import json
import plistlib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from wxshare.cli import main
from wxshare.config import ConfigError, load_config
from wxshare.dispatch import dispatch_to_orca
from wxshare.doctor import collect_doctor_report


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('''
legacy_extension_ids = ["org.example.share.personal", "org.example.share.work"]
auto_discover_orca = false
default_target = "personal"
[[targets]]
slug = "personal"
kind = "orca"
orca_target = "bot:Personal Bot"
aliases = ["work"]
[[targets]]
slug = "work"
kind = "orca"
display = "Desk"
orca_target = "bot:Work Bot"
worktree = "path:/example/work"
''', encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("WXSHARE_CONFIG", str(path))
    monkeypatch.setenv("WXSHARE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WXSHARE_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("WXSHARE_ORCA_BIN", str(tmp_path / "missing-orca"))
    return path


def test_legacy_host_unpack_and_dispatch(config, tmp_path, capsys):
    folder = tmp_path / "Library/Containers/org.example.share.work/Data/tmp"
    folder.mkdir(parents=True)
    note = folder / "work-abcdef120txt__shared_text.txt"
    note.write_text("Example note", encoding="utf-8")
    image = folder / "work-abcdef1201__example.jpg"
    image.write_bytes(b"fixture")
    assert main(["unpack", str(note), str(image), "--json", "--cleanup-source"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["target_bot"] == "work"
    assert summary["default_target"] == "personal"
    assert summary["title"] == "Example note"
    assert summary["transcript_files"] == ["shared_text.txt"]
    assert summary["attachments"][0]["rel_path"] == "example.jpg"
    assert not note.exists() and not image.exists()
    inbox = Path(summary["inbox_dir"])
    assert json.loads((inbox / "_summary.json").read_text())["target_bot"] == "work"

    args = ["dispatch", "--inbox-dir", str(inbox), "--json", "--dry-run"]
    assert main([*args, "--bot", "work", "--new-chat", "--note", "Review"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["dry_run"] and result["new_chat_requested"]
    assert result["mode"] == "launch" and result["chat_id"] is None
    assert result["bot_label"] == "Work Bot" and result["bot_display"] == "Desk"
    assert result["worktree_selector"] == "path:/example/work"
    assert "Review" in result["prompt"]
    # The popup can explicitly switch to the other configured bot.
    assert main([*args, "--bot", "personal"]) == 0
    assert json.loads(capsys.readouterr().out)["bot_label"] == "Personal Bot"
    assert main(args) == 1
    assert main([*args, "--bot", "inbox"]) == 1
    config.unlink()
    assert main([*args, "--bot", "assistant"]) == 1


def test_legacy_zip_ignores_inner_names_and_reuses_only_selected_bot(config, tmp_path, capsys):
    path = tmp_path / "work-0123abcd__report.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("personal-0123abcd__report.txt", "example")
    assert main(["unpack", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["target_bot"] == "work" and summary["title"] == "report"
    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd[1:])
        chats = [{"id": "demo", "lastActivityAt": 1000}]
        return SimpleNamespace(returncode=0, stdout=json.dumps({"chats": chats}))

    result = dispatch_to_orca(
        inbox_dir=Path(summary["inbox_dir"]), bot="work", now_ms=1100, dry_run=True,
        orca_bin=Path("/usr/bin/false"), runner=runner,
    )
    assert result["mode"] == "append" and result["chat_id"] == "demo"
    assert calls == [["bot", "chats", "--bot", "Work Bot", "--json"]]


def test_legacy_key_wins_over_alias_when_rescanning_an_inbox(config, tmp_path, capsys):
    inbox = tmp_path / "rescanned"
    inbox.mkdir()
    (inbox / "note.txt").write_text("test", encoding="utf-8")
    assert main(["dispatch", "--inbox-dir", str(inbox), "--bot", "work", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["bot_target"] == "bot:Work Bot"


def test_existing_roster_and_bot_home(config, tmp_path, capsys):
    roster = tmp_path / "bots.json"
    roster.write_text(json.dumps({"bots": {"work": {"orca_target": "bot:Example Desk"}}}))
    config.write_text(f'legacy_extension_ids = ["org.example.share.work"]\nbots_file = "{roster}"\n')
    bot_home = tmp_path / ".orca/bots/desk-directory"
    bot_home.mkdir(parents=True)
    (bot_home / "bot.json").write_text(json.dumps({"name": "Example Desk", "agent": "codex"}))
    path = tmp_path / "work-01234567__note.txt"
    path.write_text("test", encoding="utf-8")
    assert main(["unpack", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["target_bot"] == "work"
    args = ["dispatch", "--inbox-dir", summary["inbox_dir"], "--bot", "work", "--new-chat", "--dry-run", "--json"]
    assert main(args) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["worktree_selector"] == f"path:{bot_home}" and reply["agent"] == "codex"
    roster.unlink()
    assert main(args) == 1


def test_missing_config_cannot_route_or_cleanup_legacy_container(config, tmp_path):
    config.unlink()
    folder = tmp_path / "Library/Containers/org.example.share.work/Data/tmp"
    folder.mkdir(parents=True)
    path = folder / "work-1234567801__example.txt"
    path.write_text("example", encoding="utf-8")
    assert main(["unpack", str(path), "--json", "--cleanup-source"]) == 1
    assert path.exists()


@pytest.mark.parametrize("ids", [
    "work", ["org.example.share.work", "org.other.personal"],
    ["org.example.share.work"] * 2, ["org.example.share.wxshare"],
])
def test_invalid_legacy_ids(config, ids):
    config.write_text("legacy_extension_ids = " + json.dumps(ids), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(config)


@pytest.mark.parametrize("source", [
    "work-0123abcd__report.txt",
    "Library/Containers/org.example.share.work/Data/tmp/report.txt",
])
def test_legacy_filename_or_container(config, tmp_path, capsys, source):
    path = tmp_path / source
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("personal-0123abcd__ignore.txt", encoding="utf-8")
    assert main(["unpack", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["target_bot"] == "work"


@pytest.mark.parametrize("sources", [
    ["unknown-deadbeef__test.txt"],
    ["work-deadbeef__test.txt", "personal-deadbeef__test.txt"],
    ["work-deadbeef__test.txt", "ordinary.txt"],
    ["Library/Containers/org.example.share.personal/Data/tmp/work-deadbeef__test.txt"],
    ["Library/Containers/org.example.share.work.extra/Data/tmp/work-deadbeef__test.txt"],
])
def test_unknown_or_conflicting_legacy_inputs_preserve_sources(config, tmp_path, sources):
    paths = [tmp_path / name for name in sources]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test", encoding="utf-8")
    assert main(["unpack", *map(str, paths), "--json", "--cleanup-source"]) == 1
    assert all(path.exists() for path in paths)


@pytest.mark.parametrize("change", ['enabled = false', 'kind = "command"\npreset = "codex"'])
def test_legacy_requires_enabled_orca_slug(config, tmp_path, change):
    config.write_text(config.read_text().replace('kind = "orca"\ndisplay', change + '\ndisplay'))
    path = tmp_path / "work-1234abcd__test.txt"
    path.write_text("test", encoding="utf-8")
    assert main(["unpack", str(path), "--json", "--cleanup-source"]) == 1
    assert path.exists()


@pytest.mark.parametrize("legacy", [True, False])
def test_generic_shares_keep_public_target_selection(config, tmp_path, capsys, legacy):
    if not legacy:
        config.write_text('default_target = "personal"\n[[targets]]\nslug = "personal"\nkind = "orca"\n')
    path = tmp_path / "wxshare-1234abcd__work-1234abcd__test.txt"
    path.write_text("test", encoding="utf-8")
    assert main(["unpack", str(path), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert "target_bot" not in summary
    assert summary["default_target"] == "personal"
    assert main(["dispatch", "--inbox-dir", summary["inbox_dir"], "--target", "inbox", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["target_kind"] == "inbox"


def test_legacy_status_checks_both_extensions(config, tmp_path, monkeypatch, capsys):
    app = tmp_path / "Share.app"
    plugins = app / "Contents/PlugIns"
    plugins.mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "org.example.share"}))
    registrations = []
    for slug in ("personal", "work"):
        bundle_id = "org.example.share." + slug
        ext = plugins / f"ShareTo{slug.title()}.appex"
        (ext / "Contents").mkdir(parents=True)
        (ext / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bundle_id}))
        registrations.append(f"+ {bundle_id}(1.0) uuid today {ext}")

    def runner(cmd, **kwargs):
        output = "\n".join(registrations) if "pluginkit" in cmd[0] else ""
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setenv("WXSHARE_BIN", "/usr/bin/false")
    monkeypatch.setattr("wxshare.cli.collect_doctor_report", lambda **kw: collect_doctor_report(runner=runner, **kw))
    args = ["status", "--json", "--app-path", str(app), "--orca-bin", "/usr/bin/false",
            "--inbox-root", str(tmp_path / "inbox")]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] and report["codesign_ok"] and report["orca_reachable"]
    assert report["app_bundle"]["bundle_id_ok"] and report["appex_bundles_present"]
    assert report["wxshare_bin_reachable"] and report["inbox_root"] == str(tmp_path / "inbox")
    assert len(report["extensions"]) == 2
    work = registrations.pop()
    assert main(args) == 1
    assert not json.loads(capsys.readouterr().out)["extensions"]["org.example.share.work"]["registered"]
    registrations.append("-" + work[1:])
    assert main(args) == 1
    assert not json.loads(capsys.readouterr().out)["extensions"]["org.example.share.work"]["enabled"]
    registrations[-1] = work
    (plugins / "ShareToWork.appex/Contents/Info.plist").unlink()
    assert main(args) == 1
    assert not json.loads(capsys.readouterr().out)["appex_bundles_present"]
