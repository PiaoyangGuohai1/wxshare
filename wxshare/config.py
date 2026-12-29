"""Unified 4-layer configuration (`CLI > WXSHARE_* env > config.toml > safe defaults`)."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_BUNDLE_ID_PREFIX = "io.wxshare"
DEFAULT_EXTENSION_NAME = "SendToOrca"
DEFAULT_EXTENSION_DISPLAY_NAME = "Send to AI"
DEFAULT_APP_INSTALL_PATH = Path("/Applications/OrcaWeChatShare.app")
DEFAULT_ORCA_APP_PATH = Path("/Applications/Orca.app")
DEFAULT_ORCA_BIN = Path("/Applications/Orca.app/Contents/Resources/bin/orca")
DEFAULT_CODESIGN_IDENTITY = "-"
DEFAULT_AGENT = "antigravity"

DEFAULT_MAX_TOTAL_BYTES = 200 * 1024 * 1024  # 200 MiB
DEFAULT_MAX_FILES = 500
DEFAULT_PREVIEW_MAX_CHARS = 12_000
DEFAULT_ZERO_POPUP = True
DEFAULT_MAX_IDLE_HOURS = 6.0

VALID_TARGET_KINDS = ("orca", "command", "inbox")
VALID_COMMAND_MODES = ("terminal", "background")

COMMAND_PRESETS: dict[str, dict[str, Any]] = {
    "claude": {
        "display": "Claude Code",
        "binary": "claude",
        "default_mode": "terminal",
        "terminal_argv": ("claude", "{prompt}"),
        "background_argv": ("claude", "-p", "{prompt}"),
    },
    "codex": {
        "display": "Codex",
        "binary": "codex",
        "default_mode": "terminal",
        "terminal_argv": ("codex", "{prompt}"),
        "background_argv": ("codex", "exec", "{prompt}"),
    },
    "gemini": {
        "display": "Gemini CLI",
        "binary": "gemini",
        "default_mode": "terminal",
        "terminal_argv": ("gemini", "-i", "{prompt}"),
        "background_argv": ("gemini", "-p", "{prompt}"),
    },
    "agy": {
        "display": "Antigravity",
        "binary": "agy",
        "default_mode": "terminal",
        "terminal_argv": ("agy", "-i", "{prompt}"),
        "background_argv": ("agy", "-p", "{prompt}"),
    },
    "opencode": {
        "display": "OpenCode",
        "binary": "opencode",
        "default_mode": "terminal",
        "terminal_argv": ("opencode", "--prompt", "{prompt}"),
        "background_argv": ("opencode", "run", "{prompt}"),
    },
}

DEFAULT_INSTRUCTION = (
    "Summarize the key points from this shared WeChat content, highlight notable links "
    "or attachments, and propose a plan before taking any external or destructive action."
)

DEFAULT_PROMPT_TEMPLATE = (
    "Shared from WeChat on macOS to {bot_display}: {title}\n\n"
    "Instruction: {instruction}\n\n"
    "Payload summary: {summary_stats}\n"
    "{wechat_urls_section}"
    "Read the local handoff manifest first: {handoff_path} (inbox directory: {inbox_dir})."
)

_BUNDLE_ID_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z][A-Za-z0-9-]*)+$")


class ConfigError(ValueError):
    """Raised when `config.toml` or `WXSHARE_*` settings fail validation."""


def default_config_dir(
    home: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    eff_home = (home if home is not None else Path.home()).expanduser()
    raw_dir = env.get("WXSHARE_CONFIG_DIR", "").strip()
    if raw_dir:
        return expand_user_path(raw_dir, home=eff_home)
    return eff_home / ".config" / "wxshare"


def default_config_path(
    home: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    eff_home = (home if home is not None else Path.home()).expanduser()
    raw_cfg = env.get("WXSHARE_CONFIG", "").strip()
    if raw_cfg:
        return expand_user_path(raw_cfg, home=eff_home)
    return default_config_dir(eff_home, environ=env) / "config.toml"


def default_state_dir(
    home: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    eff_home = (home if home is not None else Path.home()).expanduser()
    raw_state = env.get("WXSHARE_STATE_DIR", "").strip()
    if raw_state:
        return expand_user_path(raw_state, home=eff_home)
    return eff_home / ".local" / "share" / "wxshare"


def expand_user_path(raw: str | Path, *, home: Path | None = None) -> Path:
    if isinstance(raw, Path):
        raw_str = str(raw).strip()
    else:
        raw_str = str(raw).strip()
    if not raw_str:
        raise ConfigError("Configured path value must be non-empty")
    if home is not None:
        eff_home = home.expanduser()
        if raw_str == "~":
            return eff_home
        if raw_str.startswith("~/"):
            return eff_home / raw_str[2:]
    return Path(raw_str).expanduser()


def validate_bundle_id_prefix(prefix: str) -> str:
    cleaned = (prefix or "").strip().strip(".")
    if not _BUNDLE_ID_PREFIX_RE.match(cleaned):
        raise ConfigError(
            f"Invalid bundle_id_prefix {prefix!r}; expected reverse-DNS prefix like 'io.wxshare'"
        )
    return cleaned


def _resolve_default_orca_bin() -> Path:
    if DEFAULT_ORCA_BIN.is_file():
        return DEFAULT_ORCA_BIN
    found = shutil.which("orca")
    if found:
        return Path(found)
    return DEFAULT_ORCA_BIN


@dataclass(frozen=True)
class WxshareConfig:
    config_path: Path
    config_dir: Path
    state_dir: Path
    inbox_dir: Path
    drop_dir: Path | None = None
    bots_file: Path | None = None
    inline_bots: tuple[dict[str, Any], ...] = ()
    inline_targets: tuple[dict[str, Any], ...] = ()
    auto_discover_orca: bool = True
    bundle_id_prefix: str = DEFAULT_BUNDLE_ID_PREFIX
    app_install_path: Path = DEFAULT_APP_INSTALL_PATH
    extension_display_name: str = DEFAULT_EXTENSION_DISPLAY_NAME
    default_bot: str = ""
    prompt_template: str = DEFAULT_PROMPT_TEMPLATE
    orca_bin: Path = DEFAULT_ORCA_BIN
    codesign_identity: str = DEFAULT_CODESIGN_IDENTITY
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    max_files: int = DEFAULT_MAX_FILES
    preview_max_chars: int = DEFAULT_PREVIEW_MAX_CHARS
    zero_popup: bool = DEFAULT_ZERO_POPUP
    max_idle_hours: float = DEFAULT_MAX_IDLE_HOURS
    legacy_extension_ids: tuple[str, ...] = ()

    @property
    def host_bundle_id(self) -> str:
        return f"{self.bundle_id_prefix}.host"

    @property
    def extension_bundle_id(self) -> str:
        return f"{self.host_bundle_id}.{DEFAULT_EXTENSION_NAME}"

    @property
    def legacy_bot_slugs(self) -> tuple[str, ...]:
        return tuple(ext.rsplit(".", 1)[1] for ext in self.legacy_extension_ids)

    @property
    def prefs_path(self) -> Path:
        return self.state_dir / "prefs.json"

    @property
    def default_target(self) -> str:
        return self.default_bot


def load_config(
    config_path: Path | str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> WxshareConfig:
    """Load `WxshareConfig` with strict precedence: `WXSHARE_*` env > `config.toml` > defaults."""
    env = os.environ if environ is None else environ
    eff_home = (home if home is not None else Path.home()).expanduser()

    if config_path is not None and str(config_path).strip():
        resolved_cfg_path = expand_user_path(config_path, home=eff_home)
        resolved_cfg_dir = resolved_cfg_path.parent
    else:
        resolved_cfg_path = default_config_path(eff_home, environ=env)
        resolved_cfg_dir = default_config_dir(eff_home, environ=env)

    toml_data: dict[str, Any] = {}
    inline_bots_raw: list[dict[str, Any]] = []
    inline_targets_raw: list[dict[str, Any]] = []

    if resolved_cfg_path.is_file():
        try:
            raw_bytes = resolved_cfg_path.read_bytes()
            parsed = tomllib.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"Failed to parse config file {resolved_cfg_path}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ConfigError(f"Expected TOML table in {resolved_cfg_path}")

        nested = parsed.get("wxshare")
        if isinstance(nested, dict):
            toml_data.update(nested)
        for key, val in parsed.items():
            if key != "wxshare":
                toml_data[key] = val

        raw_bots = toml_data.get("bots")
        if raw_bots is not None:
            if not isinstance(raw_bots, list) or not all(isinstance(b, dict) for b in raw_bots):
                raise ConfigError("Config '[[bots]]' must be an array of tables")
            inline_bots_raw = [dict(item) for item in raw_bots]

        raw_targets = toml_data.get("targets")
        if raw_targets is not None:
            if not isinstance(raw_targets, list) or not all(isinstance(t, dict) for t in raw_targets):
                raise ConfigError("Config '[[targets]]' must be an array of tables")
            inline_targets_raw = [dict(item) for item in raw_targets]

    raw_state_dir = env.get("WXSHARE_STATE_DIR", "").strip() or toml_data.get("state_dir")
    state_dir = (
        expand_user_path(raw_state_dir, home=eff_home)
        if raw_state_dir
        else (eff_home / ".local" / "share" / "wxshare")
    )

    raw_inbox_dir = env.get("WXSHARE_INBOX_DIR", "").strip() or toml_data.get("inbox_dir")
    inbox_dir = (
        expand_user_path(raw_inbox_dir, home=eff_home)
        if raw_inbox_dir
        else (state_dir / "inbox")
    )

    raw_drop_dir_env = env.get("WXSHARE_DROP_DIR", "").strip()
    raw_drop_dir_toml = toml_data.get("drop_dir")
    raw_drop_dir = raw_drop_dir_env if raw_drop_dir_env else raw_drop_dir_toml
    drop_dir: Path | None = None
    if raw_drop_dir is not None and str(raw_drop_dir).strip():
        drop_dir = expand_user_path(str(raw_drop_dir).strip(), home=eff_home)

    raw_bots_file_env = env.get("WXSHARE_BOTS_FILE", "").strip()
    raw_bots_file_toml = toml_data.get("bots_file")
    raw_bots_file = raw_bots_file_env if raw_bots_file_env else raw_bots_file_toml
    bots_file: Path | None = None
    if raw_bots_file is not None:
        bf_str = str(raw_bots_file).strip()
        if bf_str and bf_str.lower() != "auto":
            bots_file = expand_user_path(bf_str, home=eff_home)

    raw_prefix = (
        env.get("WXSHARE_BUNDLE_ID_PREFIX", "").strip()
        or str(toml_data.get("bundle_id_prefix") or DEFAULT_BUNDLE_ID_PREFIX).strip()
    )
    bundle_id_prefix = validate_bundle_id_prefix(raw_prefix)

    legacy_ids = toml_data.get("legacy_extension_ids", [])
    if not isinstance(legacy_ids, list):
        raise ConfigError("legacy_extension_ids must be an array of bundle IDs")
    for item in legacy_ids:
        if not isinstance(item, str) or not _BUNDLE_ID_PREFIX_RE.fullmatch(item):
            raise ConfigError("Invalid legacy extension bundle ID")
        slug = item.rsplit(".", 1)[1]
        if slug in ("wxshare", "inbox") or slug != slug.lower() or len(slug) > 32:
            raise ConfigError("Legacy extension IDs must end in lowercase bot slugs")
    if len(set(legacy_ids)) != len(legacy_ids) or len({item.rsplit(".", 1)[0] for item in legacy_ids}) > 1:
        raise ConfigError("Legacy extensions must have distinct IDs under one host bundle ID")

    raw_app_path = (
        env.get("WXSHARE_APP_INSTALL_PATH", "").strip()
        or toml_data.get("app_install_path")
    )
    app_install_path = (
        expand_user_path(raw_app_path, home=eff_home)
        if raw_app_path
        else DEFAULT_APP_INSTALL_PATH
    )

    raw_disp = (
        env.get("WXSHARE_EXTENSION_DISPLAY_NAME", "").strip()
        or str(toml_data.get("extension_display_name") or DEFAULT_EXTENSION_DISPLAY_NAME).strip()
    )
    if not raw_disp:
        raise ConfigError("extension_display_name must be non-empty")

    raw_default_bot = (
        env.get("WXSHARE_DEFAULT_TARGET", "").strip()
        or env.get("WXSHARE_DEFAULT_BOT", "").strip()
        or str(toml_data.get("default_target") or toml_data.get("default_bot") or "").strip()
    )

    if "auto_discover_orca" in toml_data:
        ado_val = toml_data["auto_discover_orca"]
        if not isinstance(ado_val, bool):
            raise ConfigError(f"Invalid auto_discover_orca {ado_val!r}: expected boolean")
        auto_discover_orca = ado_val
    else:
        auto_discover_orca = True

    raw_prompt_env = env.get("WXSHARE_PROMPT_TEMPLATE", "").strip()
    if raw_prompt_env:
        prompt_template = raw_prompt_env
    elif "prompt_template" in toml_data:
        pt_val = toml_data["prompt_template"]
        if not isinstance(pt_val, str) or not pt_val.strip():
            raise ConfigError("Config 'prompt_template' must be a non-empty string")
        prompt_template = pt_val.strip()
    else:
        prompt_template = DEFAULT_PROMPT_TEMPLATE

    raw_orca_bin = env.get("WXSHARE_ORCA_BIN", "").strip() or toml_data.get("orca_bin")
    orca_bin = (
        expand_user_path(raw_orca_bin, home=eff_home)
        if raw_orca_bin
        else _resolve_default_orca_bin()
    )

    raw_sign_id = (
        env.get("WXSHARE_CODESIGN_IDENTITY", "").strip()
        or str(toml_data.get("codesign_identity") or DEFAULT_CODESIGN_IDENTITY).strip()
    )
    if not raw_sign_id:
        raw_sign_id = DEFAULT_CODESIGN_IDENTITY

    max_total_bytes = _parse_positive_int(
        toml_data.get("max_total_bytes", DEFAULT_MAX_TOTAL_BYTES),
        field_name="max_total_bytes",
    )
    max_files = _parse_positive_int(
        toml_data.get("max_files", DEFAULT_MAX_FILES),
        field_name="max_files",
    )
    preview_max_chars = _parse_positive_int(
        toml_data.get("preview_max_chars", DEFAULT_PREVIEW_MAX_CHARS),
        field_name="preview_max_chars",
    )

    raw_zero_popup_env = env.get("WXSHARE_ZERO_POPUP", "").strip()
    if raw_zero_popup_env:
        zero_popup = _parse_bool(raw_zero_popup_env, field_name="WXSHARE_ZERO_POPUP")
    elif "zero_popup" in toml_data:
        zp_val = toml_data["zero_popup"]
        if not isinstance(zp_val, bool):
            raise ConfigError(f"Invalid zero_popup {zp_val!r}: expected boolean")
        zero_popup = zp_val
    else:
        zero_popup = DEFAULT_ZERO_POPUP

    raw_max_idle_env = env.get("WXSHARE_MAX_IDLE_HOURS", "").strip()
    if raw_max_idle_env:
        max_idle_hours = _parse_non_negative_float(
            raw_max_idle_env,
            field_name="WXSHARE_MAX_IDLE_HOURS",
        )
    elif "max_idle_hours" in toml_data:
        max_idle_hours = _parse_non_negative_float(
            toml_data["max_idle_hours"],
            field_name="max_idle_hours",
        )
    else:
        max_idle_hours = DEFAULT_MAX_IDLE_HOURS

    return WxshareConfig(
        config_path=resolved_cfg_path,
        config_dir=resolved_cfg_dir,
        state_dir=state_dir,
        inbox_dir=inbox_dir,
        drop_dir=drop_dir,
        bots_file=bots_file,
        inline_bots=tuple(inline_bots_raw),
        inline_targets=tuple(inline_targets_raw),
        auto_discover_orca=auto_discover_orca,
        bundle_id_prefix=bundle_id_prefix,
        legacy_extension_ids=tuple(legacy_ids),
        app_install_path=app_install_path,
        extension_display_name=raw_disp,
        default_bot=raw_default_bot,
        prompt_template=prompt_template,
        orca_bin=orca_bin,
        codesign_identity=raw_sign_id,
        max_total_bytes=max_total_bytes,
        max_files=max_files,
        preview_max_chars=preview_max_chars,
        zero_popup=zero_popup,
        max_idle_hours=max_idle_hours,
    )


def _parse_bool(val: Any, *, field_name: str) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise ConfigError(f"Invalid {field_name} {val!r}: expected boolean")


def _parse_non_negative_float(val: Any, *, field_name: str) -> float:
    if isinstance(val, bool):
        raise ConfigError(f"Invalid {field_name} {val!r}: expected non-negative number")
    try:
        parsed = float(val)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid {field_name} {val!r}: expected non-negative number") from exc
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ConfigError(f"{field_name} must be a non-negative finite number")
    return parsed


def _parse_positive_int(val: Any, *, field_name: str) -> int:
    if isinstance(val, bool):
        raise ConfigError(f"Invalid {field_name} {val!r}: expected positive integer")
    try:
        parsed = int(val)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid {field_name} {val!r}: expected positive integer") from exc
    if parsed <= 0:
        raise ConfigError(f"{field_name} must be a positive integer")
    return parsed


def load_prefs(state_dir: Path) -> dict[str, Any]:
    """Read `~/.local/share/wxshare/prefs.json` if present."""
    prefs_file = state_dir.expanduser() / "prefs.json"
    if not prefs_file.is_file():
        return {}
    try:
        data = json.loads(prefs_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_prefs(state_dir: Path, *, last_bot: str) -> Path:
    """Persist `last_bot` into `<state_dir>/prefs.json` with `0700` dir and `0600` file permissions."""
    resolved_dir = state_dir.expanduser()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(resolved_dir, 0o700)

    prefs = load_prefs(resolved_dir)
    prefs["last_bot"] = last_bot.strip()

    prefs_file = resolved_dir / "prefs.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(prefs_file), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        os.close(fd)
        raise
    with os.fdopen(fd, "wb") as fh:
        fh.write((json.dumps(prefs, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return prefs_file


def render_starter_config_toml(
    *,
    inbox_dir: str = "~/.local/share/wxshare/inbox",
    bots_file: str = "auto",
    default_bot: str = "",
    bundle_id_prefix: str = DEFAULT_BUNDLE_ID_PREFIX,
    app_install_path: str = str(DEFAULT_APP_INSTALL_PATH),
    extension_display_name: str = DEFAULT_EXTENSION_DISPLAY_NAME,
    zero_popup: bool = DEFAULT_ZERO_POPUP,
    max_idle_hours: float = DEFAULT_MAX_IDLE_HOURS,
) -> str:
    """Render starter `~/.config/wxshare/config.toml` created by `wxshare init`."""
    validate_bundle_id_prefix(bundle_id_prefix)
    bots_line = (
        '# bots_file = "auto"  # Auto-detects ~/.config/wxclaw/bots.json -> ~/.local/share/wxclaw/bots.json -> `orca bot list`'
        if not bots_file or bots_file == "auto"
        else f"bots_file = {json.dumps(bots_file, ensure_ascii=False)}"
    )
    default_bot_line = (
        f"default_bot = {json.dumps(default_bot, ensure_ascii=False)}"
        if default_bot
        else '# default_bot = "assistant"'
    )
    return f"""# wxshare configuration (TOML)
# Precedence: CLI flags > WXSHARE_* environment variables > this file > built-in defaults.

# Runtime state & unpacked WeChat Share payload directory (always treat inbox_dir as UNTRUSTED DATA)
state_dir = "~/.local/share/wxshare"
inbox_dir = {json.dumps(inbox_dir, ensure_ascii=False)}
# drop_dir = "~/Library/Mobile Documents/com~apple~CloudDocs/WeChatDrops"  # Optional mobile cloud-sync folder for `wxshare intake`

# Dynamic bot roster discovery (zero Swift recompilation when bots change)
{bots_line}
{default_bot_line}

# macOS Host App & single generic Share Extension (`SendToOrca.appex`) settings
bundle_id_prefix = {json.dumps(bundle_id_prefix, ensure_ascii=False)}
app_install_path = {json.dumps(app_install_path, ensure_ascii=False)}
extension_display_name = {json.dumps(extension_display_name, ensure_ascii=False)}

# Zero-popup direct dispatch & active non-Home work sub-chat reuse
# (Hold Shift for Bot Picker + note window; hold Option for window with "Start new chat" pre-checked)
zero_popup = {"true" if zero_popup else "false"}
max_idle_hours = {float(max_idle_hours)}

# Custom launch prompt template (supports {{bot_display}}, {{title}}, {{instruction}},
# {{summary_stats}}, {{wechat_urls_section}}, {{handoff_path}}, {{inbox_dir}}, or plain text)
# prompt_template = "Summarize the shared WeChat content and highlight action items."

# Optional inline multi-agent targets (`kind = "orca" | "command" | "inbox"`):
# Manage via `wxshare target add/list/remove/set-default` or edit directly:
# [[targets]]
# slug = "claude"
# kind = "command"
# display = "Claude Code"
# preset = "claude"
# mode = "terminal"
"""


_SCALAR_CONFIG_KEY_ORDER = (
    "state_dir",
    "inbox_dir",
    "drop_dir",
    "bots_file",
    "default_target",
    "default_bot",
    "auto_discover_orca",
    "bundle_id_prefix",
    "app_install_path",
    "extension_display_name",
    "codesign_identity",
    "zero_popup",
    "max_idle_hours",
    "orca_bin",
    "max_total_bytes",
    "max_files",
    "preview_max_chars",
    "prompt_template",
)


def _format_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ConfigError(f"Cannot serialize non-finite float {val!r} to TOML")
        return repr(val)
    if isinstance(val, Path):
        return json.dumps(str(val), ensure_ascii=False)
    if isinstance(val, str):
        if "\n" in val and '"""' not in val and not val.endswith('"'):
            escaped = val.replace("\\", "\\\\")
            return f'"""\n{escaped}"""'
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, (list, tuple)):
        return "[" + ", ".join(_format_toml_value(item) for item in val) + "]"
    raise ConfigError(f"Unsupported TOML value type: {type(val).__name__}")


def _write_raw_0600(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        os.close(fd)
        raise
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def read_raw_config_dict(config_path: Path) -> dict[str, Any]:
    """Read raw `config.toml` dictionary (flattening optional `[wxshare]` table) or return starter defaults."""
    if not config_path.is_file():
        return {
            "state_dir": "~/.local/share/wxshare",
            "inbox_dir": "~/.local/share/wxshare/inbox",
            "bundle_id_prefix": DEFAULT_BUNDLE_ID_PREFIX,
            "app_install_path": str(DEFAULT_APP_INSTALL_PATH),
            "extension_display_name": DEFAULT_EXTENSION_DISPLAY_NAME,
            "zero_popup": DEFAULT_ZERO_POPUP,
            "max_idle_hours": DEFAULT_MAX_IDLE_HOURS,
        }
    try:
        parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Failed to parse config file {config_path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ConfigError(f"Expected TOML table in {config_path}")
    merged: dict[str, Any] = {}
    nested = parsed.get("wxshare")
    if isinstance(nested, dict):
        merged.update(nested)
    for k, v in parsed.items():
        if k != "wxshare":
            merged[k] = v
    return merged


def write_raw_config_dict(config_path: Path, data: Mapping[str, Any]) -> None:
    """Serialize `data` (scalars + `[[targets]]` + `[[bots]]`) to `config_path` (`0600`) and verify parseability."""
    lines: list[str] = [
        "# wxshare configuration (TOML)",
        "# Precedence: CLI flags > WXSHARE_* environment variables > this file > built-in defaults.",
        "",
    ]

    array_table_keys = ("targets", "bots")
    emitted: set[str] = set()

    for key in _SCALAR_CONFIG_KEY_ORDER:
        if key in data and data[key] is not None:
            lines.append(f"{key} = {_format_toml_value(data[key])}")
            emitted.add(key)

    for key, val in data.items():
        if key in emitted or key in array_table_keys or val is None or isinstance(val, dict):
            continue
        lines.append(f"{key} = {_format_toml_value(val)}")
        emitted.add(key)

    for table_name in array_table_keys:
        items = data.get(table_name)
        if not items:
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            lines.append("")
            lines.append(f"[[{table_name}]]")
            for k, v in item.items():
                if v is None or v == "" or v == [] or v == ():
                    continue
                lines.append(f"{k} = {_format_toml_value(v)}")

    rendered = "\n".join(lines).rstrip() + "\n"
    # Verify generated TOML parses cleanly before touching disk
    tomllib.loads(rendered)
    _write_raw_0600(config_path, rendered.encode("utf-8"))
