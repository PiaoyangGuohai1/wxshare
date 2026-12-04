"""Unit tests for unified 4-layer configuration (`wxshare.config`) and dynamic bot discovery (`wxshare.bots`)."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from wxshare.bots import discover_bots, resolve_bot_target
from wxshare.config import (
    ConfigError,
    load_config,
    load_prefs,
    save_prefs,
)


def test_four_layer_config_precedence_and_defaults(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    # Layer 4: Safe built-in defaults
    cfg_default = load_config(environ={}, home=fake_home)
    assert cfg_default.config_path == fake_home / ".config" / "wxshare" / "config.toml"
    assert cfg_default.state_dir == fake_home / ".local" / "share" / "wxshare"
    assert cfg_default.inbox_dir == fake_home / ".local" / "share" / "wxshare" / "inbox"
    assert cfg_default.bundle_id_prefix == "io.wxshare"
    assert cfg_default.host_bundle_id == "io.wxshare.host"
    assert cfg_default.extension_bundle_id == "io.wxshare.host.SendToOrca"
    assert cfg_default.extension_display_name == "Send to AI"
    assert str(cfg_default.app_install_path) == "/Applications/OrcaWeChatShare.app"
    assert cfg_default.drop_dir is None
    assert cfg_default.zero_popup is True
    assert cfg_default.max_idle_hours == 6.0

    # Layer 3: TOML file overrides defaults
    cfg_dir = fake_home / ".config" / "wxshare"
    cfg_dir.mkdir(parents=True)
    toml_file = cfg_dir / "config.toml"
    toml_file.write_text(
        'inbox_dir = "~/CustomInbox"\n'
        'drop_dir = "~/MobileDrops"\n'
        'bundle_id_prefix = "org.example.wxshare"\n'
        'extension_display_name = "Forward to Orca"\n'
        'default_bot = "work"\n'
        'zero_popup = false\n'
        'max_idle_hours = 2.5\n'
        'prompt_template = "Summarize action items."\n',
        encoding="utf-8",
    )
    cfg_toml = load_config(environ={}, home=fake_home)
    assert cfg_toml.inbox_dir == fake_home / "CustomInbox"
    assert cfg_toml.drop_dir == fake_home / "MobileDrops"
    assert cfg_toml.host_bundle_id == "org.example.wxshare.host"
    assert cfg_toml.extension_bundle_id == "org.example.wxshare.host.SendToOrca"
    assert cfg_toml.extension_display_name == "Forward to Orca"
    assert cfg_toml.default_bot == "work"
    assert cfg_toml.zero_popup is False
    assert cfg_toml.max_idle_hours == 2.5
    assert cfg_toml.prompt_template == "Summarize action items."

    # Layer 2: Environment variables override TOML
    env_override = {
        "WXSHARE_INBOX_DIR": str(tmp_path / "env_inbox"),
        "WXSHARE_DROP_DIR": str(tmp_path / "env_drop"),
        "WXSHARE_BUNDLE_ID_PREFIX": "dev.acme.bridge",
        "WXSHARE_DEFAULT_BOT": "research",
        "WXSHARE_ZERO_POPUP": "true",
        "WXSHARE_MAX_IDLE_HOURS": "12",
        "WXSHARE_PROMPT_TEMPLATE": "Custom env prompt: {title}",
    }
    cfg_env = load_config(environ=env_override, home=fake_home)
    assert cfg_env.inbox_dir == tmp_path / "env_inbox"
    assert cfg_env.drop_dir == tmp_path / "env_drop"
    assert cfg_env.host_bundle_id == "dev.acme.bridge.host"
    assert cfg_env.default_bot == "research"
    assert cfg_env.zero_popup is True
    assert cfg_env.max_idle_hours == 12.0
    assert cfg_env.prompt_template == "Custom env prompt: {title}"

    # WXSHARE_CONFIG_DIR override
    alt_cfg_dir = tmp_path / "alt_cfg"
    alt_cfg_dir.mkdir()
    (alt_cfg_dir / "config.toml").write_text('default_bot = "altbot"\n', encoding="utf-8")
    cfg_alt = load_config(environ={"WXSHARE_CONFIG_DIR": str(alt_cfg_dir)}, home=fake_home)
    assert cfg_alt.config_path == alt_cfg_dir / "config.toml"
    assert cfg_alt.default_bot == "altbot"


def test_invalid_bundle_id_prefix_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="bundle_id_prefix"):
        load_config(
            environ={"WXSHARE_BUNDLE_ID_PREFIX": "bad prefix; rm -rf"},
            home=tmp_path,
        )


def test_zero_popup_and_max_idle_hours_validation_and_example_toml(tmp_path: Path) -> None:
    example_path = Path(__file__).resolve().parents[1] / "examples" / "config.example.toml"
    cfg_example = load_config(example_path, environ={}, home=tmp_path)
    assert cfg_example.extension_display_name == "Send to AI"
    assert cfg_example.extension_bundle_id == "io.wxshare.host.SendToOrca"
    assert cfg_example.zero_popup is True
    assert cfg_example.max_idle_hours == 6.0

    # Zero max_idle_hours is allowed (disables active sub-chat reuse)
    cfg_zero_idle = load_config(environ={"WXSHARE_MAX_IDLE_HOURS": "0"}, home=tmp_path)
    assert cfg_zero_idle.max_idle_hours == 0.0

    with pytest.raises(ConfigError, match="WXSHARE_ZERO_POPUP"):
        load_config(environ={"WXSHARE_ZERO_POPUP": "maybe"}, home=tmp_path)

    with pytest.raises(ConfigError, match="WXSHARE_MAX_IDLE_HOURS"):
        load_config(environ={"WXSHARE_MAX_IDLE_HOURS": "-1.5"}, home=tmp_path)

    with pytest.raises(ConfigError, match="WXSHARE_MAX_IDLE_HOURS"):
        load_config(environ={"WXSHARE_MAX_IDLE_HOURS": "nan"}, home=tmp_path)

    bad_toml = tmp_path / "bad_zero_popup.toml"
    bad_toml.write_text('zero_popup = "yes"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="zero_popup"):
        load_config(bad_toml, environ={}, home=tmp_path)


def test_prefs_saved_with_0600_and_selected_as_default_bot(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    prefs_path = save_prefs(state_dir, last_bot="work")
    assert prefs_path.is_file()
    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(prefs_path.stat().st_mode) == 0o600
    assert load_prefs(state_dir)["last_bot"] == "work"


def test_bot_discovery_wxclaw_sharing_inline_and_orca_bot_list_fallback(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    # 1. Live `orca bot list --json` fallback when no bots.json exists
    fake_orca = tmp_path / "orca"
    fake_orca.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_orca.chmod(0o755)

    def fake_orca_runner(cmd, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "ok": True,
                    "result": {
                        "bots": [
                            {"id": "111", "name": "Research Helper", "agent": "antigravity", "paused": False},
                            {"id": "222", "name": "Code Reviewer", "agent": "claude", "paused": False},
                            {"id": "333", "name": "Paused Bot", "agent": "claude", "paused": True},
                        ]
                    },
                }
            ),
            stderr="",
        )

    cfg = load_config(environ={"WXSHARE_ORCA_BIN": str(fake_orca)}, home=fake_home)
    disc_live = discover_bots(cfg, home=fake_home, runner=fake_orca_runner)
    assert disc_live.source == "orca_bot_list"
    assert [b.slug for b in disc_live.bots] == ["research-helper", "code-reviewer"]
    assert disc_live.bots[0].orca_target == "bot:Research Helper"
    assert disc_live.bots[1].agent == "claude"

    # 2. Auto-detect shared `~/.local/share/wxclaw/bots.json` (and honor `"wxshare": false`)
    wxclaw_share = fake_home / ".local" / "share" / "wxclaw"
    wxclaw_share.mkdir(parents=True)
    (wxclaw_share / "bots.json").write_text(
        json.dumps(
            {
                "replace_defaults": True,
                "bots": {
                    "front": {
                        "display": "Front",
                        "orca_target": "bot:front-desk",
                        "wxshare": False,
                    },
                    "assistant": {
                        "display": "Assistant",
                        "orca_target": "bot:assistant",
                        "aliases": ["personal"],
                    },
                    "work": {
                        "display": "Work",
                        "orca_target": "bot:work-assistant",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    disc_wxclaw = discover_bots(cfg, home=fake_home, runner=fake_orca_runner)
    assert disc_wxclaw.source == "wxclaw_auto"
    assert [b.slug for b in disc_wxclaw.bots] == ["assistant", "work"]
    assert resolve_bot_target("personal", disc_wxclaw).orca_target == "bot:assistant"

    # Remembered `last_bot` in prefs.json takes precedence for `default_bot`
    save_prefs(cfg.state_dir, last_bot="work")
    disc_remembered = discover_bots(cfg, home=fake_home, runner=fake_orca_runner)
    assert disc_remembered.default_bot == "work"

    # 3. `~/.config/wxclaw/bots.json` takes precedence over `~/.local/share/wxclaw/bots.json`
    wxclaw_cfg_dir = fake_home / ".config" / "wxclaw"
    wxclaw_cfg_dir.mkdir(parents=True)
    (wxclaw_cfg_dir / "bots.json").write_text(
        json.dumps(
            {
                "bots": {
                    "alpha": {"display": "Alpha Bot", "orca_target": "bot:alpha"},
                }
            }
        ),
        encoding="utf-8",
    )
    disc_cfg_wxclaw = discover_bots(cfg, home=fake_home, runner=fake_orca_runner)
    assert disc_cfg_wxclaw.source == "wxclaw_auto"
    assert [b.slug for b in disc_cfg_wxclaw.bots] == ["alpha"]
    # When previously remembered `work` is removed, default_bot falls back cleanly to `alpha`
    assert disc_cfg_wxclaw.default_bot == "alpha"

    # 4. Inline `[[bots]]` in `~/.config/wxshare/config.toml` takes highest priority
    wxshare_cfg_dir = fake_home / ".config" / "wxshare"
    wxshare_cfg_dir.mkdir(parents=True)
    (wxshare_cfg_dir / "config.toml").write_text(
        '[[bots]]\nslug = "solo"\ndisplay = "Solo Bot"\norca_target = "bot:solo"\n',
        encoding="utf-8",
    )
    cfg_inline = load_config(environ={}, home=fake_home)
    disc_inline = discover_bots(cfg_inline, home=fake_home, runner=fake_orca_runner)
    assert disc_inline.source == "inline_config"
    assert [b.slug for b in disc_inline.bots] == ["solo"]


def test_offline_orca_bot_dirs_scan_fallback(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    bots_root = fake_home / ".orca" / "bots"
    (bots_root / "main").mkdir(parents=True)
    (bots_root / "main" / "bot.json").write_text(
        json.dumps({"id": "abc", "name": "Daily Assistant", "agent": "antigravity"}),
        encoding="utf-8",
    )
    cfg = load_config(
        environ={"WXSHARE_ORCA_BIN": str(tmp_path / "missing_orca")},
        home=fake_home,
    )
    disc = discover_bots(cfg, home=fake_home, bots_root=bots_root)
    assert disc.source == "orca_bot_dirs"
    assert len(disc.bots) == 1
    assert disc.bots[0].display == "Daily Assistant"
    assert disc.bots[0].orca_target == "bot:Daily Assistant"
    assert disc.bots[0].agent == "antigravity"
