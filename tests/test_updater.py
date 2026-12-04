"""Unit and CLI tests for `wxshare update` (`wxshare.updater` + `wxshare.cli`)."""

from __future__ import annotations

import io
import json
import plistlib
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wxshare.cli import main
from wxshare.config import load_config
from wxshare.installer import render_host_info_plist_bytes
from wxshare.updater import (
    DEFAULT_GITHUB_REPO,
    DEFAULT_REPO_URL,
    UpdaterError,
    build_packaged_git_spec,
    check_for_updates,
    compare_versions,
    detect_install_mode,
    run_update,
    validate_git_ref,
)


class _FakeHTTPResponse:
    def __init__(self, payload: Any) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self, amt: int | None = None) -> bytes:
        return self._raw if amt is None else self._raw[:amt]

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _http_error(url: str, code: int, reason: str = "Not Found") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, reason, Message(), io.BytesIO(b"{}"))


def _make_installed_app(app_path: Path, *, bundle_id: str = "io.wxshare.host") -> Path:
    (app_path / "Contents" / "PlugIns" / "SendToOrca.appex").mkdir(parents=True, exist_ok=True)
    (app_path / "Contents" / "Info.plist").write_bytes(
        render_host_info_plist_bytes(
            host_bundle_id=bundle_id,
            wxshare_cli_path="/usr/local/bin/wxshare",
        )
    )
    return app_path


def test_version_comparison_and_ref_validation() -> None:
    assert compare_versions("0.1.0", "v0.1.0") == 0
    assert compare_versions("0.1", "0.1.0") == 0
    assert compare_versions("0.1.0", "v0.2.0") == -1
    assert compare_versions("0.2.0", "v0.10.0") == -1
    assert compare_versions("0.3.0", "v0.2.9") == 1
    assert compare_versions("0.2.0-rc1", "v0.2.0") == -1
    assert compare_versions("0.2.0", "v0.2.0-rc1") == 1

    assert validate_git_ref(None) is None
    assert validate_git_ref("   ") is None
    assert validate_git_ref("v0.2.0") == "v0.2.0"
    assert validate_git_ref("release/0.2") == "release/0.2"
    assert build_packaged_git_spec() == f"git+{DEFAULT_REPO_URL}"
    assert build_packaged_git_spec(ref="v0.2.0") == f"git+{DEFAULT_REPO_URL}@v0.2.0"

    for bad_ref in (
        "--upload-pack=evil",
        "-n",
        "../main",
        "feat..bar",
        "main@{0}",
        "branch.lock",
        "/leading",
        "trailing/",
        "bad space",
        "semi;colon",
    ):
        with pytest.raises(UpdaterError, match="Invalid git ref"):
            validate_git_ref(bad_ref)


def test_check_for_updates_github_release_and_headers(tmp_path: Path) -> None:
    editable_root = tmp_path / "repo"
    (editable_root / ".git").mkdir(parents=True)
    mode, resolved = detect_install_mode(editable_root)
    assert mode == "editable"
    assert resolved == editable_root.resolve()

    seen_requests: list[tuple[str, dict[str, str], float]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 0):
        headers = {k.lower(): v for k, v in req.header_items()}
        seen_requests.append((req.full_url, headers, timeout))
        return _FakeHTTPResponse(
            {
                "tag_name": "v0.2.0",
                "html_url": f"{DEFAULT_REPO_URL}/releases/tag/v0.2.0",
                "published_at": "2026-12-04T12:00:00Z",
            }
        )

    def fake_git_runner(cmd, **kwargs):
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="1111111111111111111111111111111111111111\n", stderr="")
        if cmd[-3:] == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="main\n", stderr="")
        raise AssertionError(f"Unexpected mutating command during --check: {cmd}")

    res = check_for_updates(
        current_version="0.1.0",
        source_root=editable_root,
        urlopen=fake_urlopen,
        runner=fake_git_runner,
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res["ok"] is True
    assert res["action"] == "check"
    assert res["repo"] == DEFAULT_GITHUB_REPO
    assert res["repo_url"] == DEFAULT_REPO_URL
    assert res["install_mode"] == "editable"
    assert res["remote_source"] == "github_release"
    assert res["installed_version"] == "0.1.0"
    assert res["latest_tag"] == "v0.2.0"
    assert res["latest_version"] == "0.2.0"
    assert res["update_available"] is True
    assert res["up_to_date"] is False
    assert res["local_branch"] == "main"

    assert len(seen_requests) == 1
    url, hdrs, timeout = seen_requests[0]
    assert url == f"https://api.github.com/repos/{DEFAULT_GITHUB_REPO}/releases/latest"
    assert hdrs["accept"] == "application/vnd.github+json"
    assert hdrs["user-agent"].startswith("wxshare/0.1.0")
    assert DEFAULT_GITHUB_REPO in hdrs["user-agent"]
    assert 5.0 <= timeout <= 10.0

    # Same version -> up_to_date is True, update_available is False
    res_same = check_for_updates(
        current_version="0.2.0",
        source_root=editable_root,
        urlopen=fake_urlopen,
        runner=fake_git_runner,
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_same["update_available"] is False
    assert res_same["up_to_date"] is True


def test_check_for_updates_falls_back_to_commits_main_on_404_and_supports_ref(tmp_path: Path) -> None:
    editable_root = tmp_path / "editable_repo"
    (editable_root / ".git").mkdir(parents=True)
    packaged_root = tmp_path / "packaged_site"
    packaged_root.mkdir(parents=True)

    remote_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    local_old_sha = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    requested_urls: list[str] = []

    def fake_urlopen_404_then_commits(req: urllib.request.Request, timeout: float = 0):
        requested_urls.append(req.full_url)
        if req.full_url.endswith("/releases/latest"):
            raise _http_error(req.full_url, 404, "Not Found")
        if req.full_url.endswith("/commits/main") or req.full_url.endswith("/commits/v0.3.0"):
            return _FakeHTTPResponse(
                {
                    "sha": remote_sha,
                    "html_url": f"{DEFAULT_REPO_URL}/commit/{remote_sha}",
                    "commit": {"committer": {"date": "2026-12-04T13:30:00Z"}},
                }
            )
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    # 1. Editable checkout with older commit -> update_available is True
    res_outdated = check_for_updates(
        current_version="0.1.0",
        source_root=editable_root,
        local_commit=local_old_sha,
        urlopen=fake_urlopen_404_then_commits,
        runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="main\n", stderr=""),
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert requested_urls == [
        f"https://api.github.com/repos/{DEFAULT_GITHUB_REPO}/releases/latest",
        f"https://api.github.com/repos/{DEFAULT_GITHUB_REPO}/commits/main",
    ]
    assert res_outdated["remote_source"] == "github_commit"
    assert res_outdated["remote_commit"] == remote_sha
    assert res_outdated["comparison"] == "commit_sha"
    assert res_outdated["update_available"] is True
    assert res_outdated["up_to_date"] is False

    # 2. Editable checkout already at remote HEAD -> update_available is False
    res_current = check_for_updates(
        current_version="0.1.0",
        source_root=editable_root,
        local_commit=remote_sha,
        urlopen=fake_urlopen_404_then_commits,
        runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="main\n", stderr=""),
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_current["update_available"] is False
    assert res_current["up_to_date"] is True

    # 3. Packaged wheel without VCS commit metadata -> honest None (`unknown_local_commit`)
    res_pkg = check_for_updates(
        current_version="0.1.0",
        source_root=packaged_root,
        urlopen=fake_urlopen_404_then_commits,
        which=lambda name: None,
    )
    assert res_pkg["install_mode"] == "packaged"
    assert res_pkg["comparison"] == "unknown_local_commit"
    assert res_pkg["update_available"] is None
    assert res_pkg["up_to_date"] is None

    # 4. Explicit `--ref v0.3.0` queries `commits/v0.3.0` directly without hitting `releases/latest`
    requested_urls.clear()
    res_ref = check_for_updates(
        ref="v0.3.0",
        current_version="0.1.0",
        source_root=editable_root,
        local_commit=local_old_sha,
        urlopen=fake_urlopen_404_then_commits,
        runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="main\n", stderr=""),
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert requested_urls == [f"https://api.github.com/repos/{DEFAULT_GITHUB_REPO}/commits/v0.3.0"]
    assert res_ref["ref"] == "v0.3.0"
    assert res_ref["update_available"] is True

    # 5. Non-404 HTTP error (e.g. 403 rate limit / 500) fails closed instead of silently falling back
    def fake_urlopen_500(req: urllib.request.Request, timeout: float = 0):
        raise _http_error(req.full_url, 500, "Internal Server Error")

    with pytest.raises(UpdaterError, match="HTTP 500"):
        check_for_updates(
            current_version="0.1.0",
            source_root=packaged_root,
            urlopen=fake_urlopen_500,
        )


def test_editable_dirty_refusal_clean_pull_and_ref_fetch_guidance(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    editable_root = tmp_path / "wxshare_checkout"
    (editable_root / ".git").mkdir(parents=True)
    (editable_root / "wxshare").mkdir(parents=True)
    (editable_root / "wxshare" / "__init__.py").write_text(
        '__version__ = "0.1.0"\n',
        encoding="utf-8",
    )

    cfg = load_config(
        environ={"WXSHARE_APP_INSTALL_PATH": str(tmp_path / "AbsentApp.app")},
        home=fake_home,
    )

    # 1. Dirty git working tree MUST fail-closed before pull/install/doctor
    dirty_calls: list[list[str]] = []

    def dirty_runner(cmd, **kwargs):
        dirty_calls.append(list(cmd))
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="11111111\n", stderr="")
        if cmd[-2:] == ["status", "--porcelain"]:
            return SimpleNamespace(returncode=0, stdout=" M wxshare/cli.py\n", stderr="")
        raise AssertionError(f"Should not execute {cmd} on dirty checkout")

    with pytest.raises(UpdaterError, match="dirty git checkout"):
        run_update(
            config=cfg,
            current_version="0.1.0",
            source_root=editable_root,
            home=fake_home,
            environ={},
            runner=dirty_runner,
            which=lambda name: "/usr/bin/git" if name == "git" else None,
        )
    assert not any("pull" in c for c in dirty_calls)
    assert not any("install" in c for c in dirty_calls)

    # 2. Clean git working tree runs `git pull --ff-only`, skips absent app rebuild, runs `doctor`
    clean_calls: list[list[str]] = []
    head_state = {"sha": "1111111111111111111111111111111111111111"}

    def clean_runner(cmd, **kwargs):
        clean_calls.append(list(cmd))
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout=head_state["sha"] + "\n", stderr="")
        if cmd[-2:] == ["status", "--porcelain"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-2:] == ["pull", "--ff-only"]:
            head_state["sha"] = "2222222222222222222222222222222222222222"
            (editable_root / "wxshare" / "__init__.py").write_text(
                '__version__ = "0.2.0"\n',
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="Updating 1111111..2222222\n", stderr="")
        if "doctor" in cmd:
            return SimpleNamespace(
                returncode=1,
                stdout=json.dumps({"healthy": False, "app_bundle": {"installed": False}}),
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    res_clean = run_update(
        config=cfg,
        current_version="0.1.0",
        source_root=editable_root,
        home=fake_home,
        environ={},
        runner=clean_runner,
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_clean["ok"] is True
    assert res_clean["action"] == "update"
    assert res_clean["install_mode"] == "editable"
    assert res_clean["previous_version"] == "0.1.0"
    assert res_clean["current_version"] == "0.2.0"
    assert res_clean["previous_commit"] == "1111111111111111111111111111111111111111"
    assert res_clean["current_commit"] == "2222222222222222222222222222222222222222"
    assert res_clean["update_command"] == ["/usr/bin/git", "-C", str(editable_root.resolve()), "pull", "--ff-only"]
    assert res_clean["post_update"]["app_exists"] is False
    assert res_clean["post_update"]["app_reinstalled"] is False
    assert res_clean["post_update"]["doctor_ran"] is True
    assert res_clean["post_update"]["doctor_healthy"] is False
    assert not any("install" in c for c in clean_calls)
    # Neither ~/.config/wxshare nor ~/.local/share/wxshare was created
    assert not (fake_home / ".config" / "wxshare").exists()
    assert not (fake_home / ".local" / "share" / "wxshare").exists()

    # 3. Editable checkout with `--ref v0.3.0` runs `git fetch --tags origin` and returns clean guidance
    fetch_calls: list[list[str]] = []

    def fetch_runner(cmd, **kwargs):
        fetch_calls.append(list(cmd))
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout=head_state["sha"] + "\n", stderr="")
        if cmd[-2:] == ["status", "--porcelain"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[-3:] == ["fetch", "--tags", "origin"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command during editable --ref fetch: {cmd}")

    res_fetch = run_update(
        config=cfg,
        ref="v0.3.0",
        current_version="0.2.0",
        source_root=editable_root,
        home=fake_home,
        environ={},
        runner=fetch_runner,
        which=lambda name: "/usr/bin/git" if name == "git" else None,
    )
    assert res_fetch["ok"] is True
    assert res_fetch["action"] == "fetch_ref"
    assert res_fetch["ref"] == "v0.3.0"
    assert res_fetch["update_command"] == [
        "/usr/bin/git",
        "-C",
        str(editable_root.resolve()),
        "fetch",
        "--tags",
        "origin",
    ]
    assert "checkout v0.3.0" in (res_fetch["guidance"] or "")
    assert res_fetch["post_update"]["skipped"] is True
    assert res_fetch["post_update"]["reason"] == "manual_checkout_required"


def test_packaged_uv_install_ref_app_sync_no_post_and_uv_missing_fallback(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "wxshare"
    state_dir = fake_home / ".local" / "share" / "wxshare"
    cfg_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)

    installed_app = _make_installed_app(tmp_path / "OrcaWeChatShare.app")
    cfg_file = cfg_dir / "config.toml"
    cfg_file.write_text(
        f'app_install_path = {json.dumps(str(installed_app))}\n'
        'default_bot = "assistant"\n',
        encoding="utf-8",
    )
    prefs_file = state_dir / "prefs.json"
    prefs_file.write_text('{"last_bot": "assistant"}\n', encoding="utf-8")

    cfg_before_bytes = cfg_file.read_bytes()
    prefs_before_bytes = prefs_file.read_bytes()
    cfg_before_mtime = cfg_file.stat().st_mtime_ns
    prefs_before_mtime = prefs_file.stat().st_mtime_ns

    packaged_root = tmp_path / "site_packages"
    packaged_root.mkdir()
    cfg = load_config(cfg_file, environ={}, home=fake_home)

    # 1. Packaged install with `--ref v0.2.0` + existing app bundle -> runs `uv tool install --force`,
    #    rebuilds app via `wxshare install --json`, and runs `wxshare doctor --json`!
    calls: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        if name == "uv":
            return "/opt/homebrew/bin/uv"
        if name == "wxshare":
            return "/Users/alice/.local/bin/wxshare"
        return None

    def pkg_runner(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:4] == ["/opt/homebrew/bin/uv", "tool", "install", "--force"]:
            return SimpleNamespace(returncode=0, stdout="Installed wxshare v0.2.0\n", stderr="")
        if cmd == ["/Users/alice/.local/bin/wxshare", "--version"]:
            return SimpleNamespace(returncode=0, stdout="wxshare 0.2.0\n", stderr="")
        if cmd[:2] == ["/Users/alice/.local/bin/wxshare", "install"]:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"ok": True, "dest_app": str(installed_app), "registered": True}),
                stderr="",
            )
        if cmd[:2] == ["/Users/alice/.local/bin/wxshare", "doctor"]:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"healthy": True}),
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    res = run_update(
        config=cfg,
        ref="v0.2.0",
        current_version="0.1.0",
        source_root=packaged_root,
        home=fake_home,
        environ={},
        runner=pkg_runner,
        which=fake_which,
    )
    assert res["ok"] is True
    assert res["install_mode"] == "packaged"
    assert res["previous_version"] == "0.1.0"
    assert res["current_version"] == "0.2.0"
    assert res["update_command"] == [
        "/opt/homebrew/bin/uv",
        "tool",
        "install",
        "--force",
        f"git+{DEFAULT_REPO_URL}@v0.2.0",
    ]
    assert res["post_update"]["app_exists"] is True
    assert res["post_update"]["app_reinstalled"] is True
    assert res["post_update"]["doctor_ran"] is True
    assert res["post_update"]["doctor_healthy"] is True
    assert ["/Users/alice/.local/bin/wxshare", "install", "--json"] in calls
    assert ["/Users/alice/.local/bin/wxshare", "doctor", "--json"] in calls

    # Verify ~/.config/wxshare and ~/.local/share/wxshare were NEVER touched!
    assert cfg_file.read_bytes() == cfg_before_bytes
    assert prefs_file.read_bytes() == prefs_before_bytes
    assert cfg_file.stat().st_mtime_ns == cfg_before_mtime
    assert prefs_file.stat().st_mtime_ns == prefs_before_mtime

    # 2. `--no-post` skips both `wxshare install` and `wxshare doctor` even when app exists
    calls.clear()
    res_no_post = run_update(
        config=cfg,
        no_post=True,
        current_version="0.1.0",
        source_root=packaged_root,
        home=fake_home,
        environ={},
        runner=pkg_runner,
        which=fake_which,
    )
    assert res_no_post["update_command"] == [
        "/opt/homebrew/bin/uv",
        "tool",
        "install",
        "--force",
        f"git+{DEFAULT_REPO_URL}",
    ]
    assert res_no_post["post_update"]["enabled"] is False
    assert res_no_post["post_update"]["skipped"] is True
    assert res_no_post["post_update"]["reason"] == "no_post"
    assert res_no_post["post_update"]["app_reinstalled"] is False
    assert res_no_post["post_update"]["doctor_ran"] is False
    assert not any(c[:2] == ["/Users/alice/.local/bin/wxshare", "install"] for c in calls)
    assert not any(c[:2] == ["/Users/alice/.local/bin/wxshare", "doctor"] for c in calls)

    # 3. Foreign bundle ID at app_install_path fails closed before overwriting
    foreign_app = tmp_path / "Foreign.app"
    (foreign_app / "Contents").mkdir(parents=True)
    (foreign_app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.othervendor.app"}, fmt=plistlib.FMT_XML)
    )
    cfg_foreign = load_config(
        cfg_file,
        environ={"WXSHARE_APP_INSTALL_PATH": str(foreign_app)},
        home=fake_home,
    )
    with pytest.raises(UpdaterError, match="bundle ID"):
        run_update(
            config=cfg_foreign,
            current_version="0.1.0",
            source_root=packaged_root,
            home=fake_home,
            environ={},
            runner=pkg_runner,
            which=fake_which,
        )

    # 4. Missing `uv` in packaged mode raises clean pipx/pip fallback instructions
    with pytest.raises(UpdaterError) as exc_info:
        run_update(
            config=cfg,
            ref="v0.2.0",
            current_version="0.1.0",
            source_root=packaged_root,
            home=fake_home,
            environ={},
            runner=pkg_runner,
            which=lambda name: None,
        )
    err_msg = str(exc_info.value)
    assert "pipx install --force" in err_msg
    assert "python3 -m pip install --upgrade" in err_msg
    assert f"git+{DEFAULT_REPO_URL}@v0.2.0" in err_msg
    assert len(exc_info.value.fallback_commands) == 2


def test_cli_update_subcommand_json_and_text_modes(tmp_path: Path, monkeypatch, capsys) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    packaged_root = tmp_path / "pkg_root"
    packaged_root.mkdir()
    installed_app = _make_installed_app(tmp_path / "OrcaWeChatShare.app")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("WXSHARE_CONFIG_DIR", str(fake_home / ".config" / "wxshare"))
    monkeypatch.setenv("WXSHARE_STATE_DIR", str(fake_home / ".local" / "share" / "wxshare"))
    monkeypatch.setenv("WXSHARE_APP_INSTALL_PATH", str(installed_app))
    monkeypatch.setattr("wxshare.updater._default_source_root", lambda: packaged_root)

    # 1. `wxshare update --check --json` and human-readable `wxshare update --check`
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeHTTPResponse(
            {
                "tag_name": "v0.2.0",
                "html_url": f"{DEFAULT_REPO_URL}/releases/tag/v0.2.0",
            }
        ),
    )
    assert main(["update", "--check", "--json"]) == 0
    chk_json = json.loads(capsys.readouterr().out)
    assert chk_json["ok"] is True
    assert chk_json["update_available"] is True
    assert chk_json["latest_version"] == "0.2.0"

    assert main(["update", "--check"]) == 0
    chk_txt = capsys.readouterr().out
    assert "Update available" in chk_txt
    assert "v0.2.0" in chk_txt

    # 2. `wxshare update --json` and human-readable `wxshare update`
    monkeypatch.setattr(
        "shutil.which",
        lambda name: "/opt/homebrew/bin/uv"
        if name == "uv"
        else ("/Users/alice/.local/bin/wxshare" if name == "wxshare" else None),
    )

    def cli_mock_runner(cmd, **kwargs):
        if cmd[:4] == ["/opt/homebrew/bin/uv", "tool", "install", "--force"]:
            return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")
        if cmd == ["/Users/alice/.local/bin/wxshare", "--version"]:
            return SimpleNamespace(returncode=0, stdout="wxshare 0.2.0\n", stderr="")
        if cmd[:2] == ["/Users/alice/.local/bin/wxshare", "install"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
        if cmd[:2] == ["/Users/alice/.local/bin/wxshare", "doctor"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"healthy": True}), stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", cli_mock_runner)

    assert main(["update", "--json"]) == 0
    upd_json = json.loads(capsys.readouterr().out)
    assert upd_json["ok"] is True
    assert upd_json["current_version"] == "0.2.0"
    assert upd_json["post_update"]["app_reinstalled"] is True
    assert upd_json["post_update"]["doctor_healthy"] is True

    assert main(["update"]) == 0
    upd_txt = capsys.readouterr().out
    assert "Updated wxshare (packaged)" in upd_txt
    assert "rebuilt & re-registered" in upd_txt
    assert "HEALTHY" in upd_txt

    # 3. Error JSON output when `uv` is missing includes `fallback_commands`
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert main(["update", "--json"]) == 1
    err_json = json.loads(capsys.readouterr().err)
    assert err_json["ok"] is False
    assert len(err_json["fallback_commands"]) == 2
