"""Unified multi-agent target & dynamic Orca Bot discovery (`orca`, `command`, and `inbox`)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wxshare.config import (
    COMMAND_PRESETS,
    VALID_COMMAND_MODES,
    VALID_TARGET_KINDS,
    ConfigError,
    WxshareConfig,
    expand_user_path,
    load_config,
    load_prefs,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")


@dataclass(frozen=True)
class BotTarget:
    slug: str
    display: str
    orca_target: str = ""
    orca_bot_name: str = ""
    kind: str = "orca"
    agent: str = ""
    worktree: str = ""
    preset: str = ""
    argv: tuple[str, ...] = ()
    mode: str = ""
    cwd: str = ""
    aliases: tuple[str, ...] = ()

    @property
    def badge_display(self) -> str:
        return f"{self.display} [{self.kind}]"

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "display": self.display,
            "kind": self.kind,
            "badge_display": self.badge_display,
            "orca_target": self.orca_target,
            "orca_bot_name": self.orca_bot_name,
            "agent": self.agent,
            "worktree": self.worktree,
            "preset": self.preset,
            "argv": list(self.argv),
            "mode": self.mode,
            "cwd": self.cwd,
            "aliases": list(self.aliases),
        }


ShareTarget = BotTarget


@dataclass(frozen=True)
class BotDiscoveryResult:
    bots: tuple[BotTarget, ...]
    source: str
    source_detail: str
    default_bot: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "source_detail": self.source_detail,
            "default_bot": self.default_bot,
            "bots": [b.to_dict() for b in self.bots],
        }


@dataclass(frozen=True)
class TargetDiscoveryResult:
    targets: tuple[BotTarget, ...]
    orca_source: str
    orca_source_detail: str
    default_target: str
    explicit_target_count: int
    orca_target_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_target": self.default_target,
            "explicit_target_count": self.explicit_target_count,
            "orca_target_count": self.orca_target_count,
            "orca_source": self.orca_source,
            "orca_source_detail": self.orca_source_detail,
            "targets": [t.to_dict() for t in self.targets],
        }


FALLBACK_BOT = BotTarget(
    slug="assistant",
    display="Assistant",
    orca_target="bot:assistant",
    orca_bot_name="assistant",
    kind="orca",
    aliases=("bot:assistant",),
)

BUILTIN_INBOX_TARGET = BotTarget(
    slug="inbox",
    display="Inbox Only",
    kind="inbox",
    aliases=("clipboard", "inbox-only"),
)


def build_clean_orca_env(home: Path | None = None) -> dict[str, str]:
    """Construct a sanitized environment free of inherited agent-session `ORCA_*` overrides."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    env: dict[str, str] = {
        "HOME": str(eff_home),
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
    }
    for passthrough in ("USER", "LOGNAME", "TMPDIR"):
        val = os.environ.get(passthrough)
        if val:
            env[passthrough] = val
    return env


def _normalize_orca_target_and_name(raw_target: str, fallback_name: str) -> tuple[str, str]:
    candidate = (raw_target or "").strip() or fallback_name.strip()
    if not candidate:
        raise ConfigError("Bot target/name must be non-empty")
    if candidate.startswith("bot:"):
        bot_name = candidate[4:].strip()
        if not bot_name:
            raise ConfigError(f"Invalid orca_target {raw_target!r}")
        return f"bot:{bot_name}", bot_name
    return f"bot:{candidate}", candidate


def _slugify_bot_name(raw_name: str, used: set[str], index: int) -> str:
    base = _SLUG_CLEAN_RE.sub("-", raw_name.strip().lower()).strip("-_")
    if not base:
        base = f"bot-{index}"
    slug = base
    suffix = 2
    while slug in used:
        slug = f"{base}-{suffix}"
        suffix += 1
    used.add(slug)
    return slug


def validate_target_slug(raw_slug: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", (raw_slug or "").strip().lower()).strip("-_")
    if not cleaned:
        raise ConfigError(f"Invalid target slug {raw_slug!r}: expected letters, digits, '-' or '_'")
    return cleaned


def resolve_preset_argv(preset: str, mode: str) -> tuple[str, ...]:
    key = (preset or "").strip().lower()
    if key not in COMMAND_PRESETS:
        allowed = ", ".join(sorted(COMMAND_PRESETS))
        raise ConfigError(f"Unknown command preset {preset!r}; available presets: {allowed}")
    info = COMMAND_PRESETS[key]
    if mode == "background":
        return tuple(info["background_argv"])
    return tuple(info["terminal_argv"])


def _parse_bot_entry_dict(
    raw_slug: str,
    entry: dict[str, Any],
    *,
    used_slugs: set[str],
    index: int,
) -> BotTarget | None:
    if entry.get("wxshare") is False or entry.get("enabled") is False:
        return None

    display = str(entry.get("display") or entry.get("name") or raw_slug).strip()
    raw_target = str(
        entry.get("orca_target")
        or entry.get("orca_bot")
        or entry.get("target")
        or entry.get("name")
        or display
        or raw_slug
    ).strip()
    orca_target, orca_bot_name = _normalize_orca_target_and_name(raw_target, display or raw_slug)

    slug_seed = str(entry.get("slug") or raw_slug or orca_bot_name).strip()
    clean_slug = slug_seed.lower()
    if not clean_slug or clean_slug in used_slugs:
        clean_slug = _slugify_bot_name(slug_seed or orca_bot_name, used_slugs, index)
    else:
        used_slugs.add(clean_slug)

    raw_aliases = entry.get("aliases") or []
    if not isinstance(raw_aliases, (list, tuple)):
        raise ConfigError(f"Bot {clean_slug!r} 'aliases' must be a list of strings")

    alias_list: list[str] = []
    for item in (*raw_aliases, display, orca_target, orca_bot_name):
        s = str(item).strip()
        if s and s not in alias_list and s.lower() != clean_slug:
            alias_list.append(s)

    agent = str(entry.get("agent") or "").strip()
    worktree = str(entry.get("worktree") or "").strip()

    return BotTarget(
        slug=clean_slug,
        display=display or orca_bot_name,
        orca_target=orca_target,
        orca_bot_name=orca_bot_name,
        kind="orca",
        agent=agent,
        worktree=worktree,
        aliases=tuple(alias_list),
    )


def _parse_target_entry_dict(
    entry: dict[str, Any],
    *,
    used_slugs: set[str],
    index: int,
    source_label: str = "config.toml",
) -> BotTarget | None:
    if entry.get("wxshare") is False or entry.get("enabled") is False:
        return None

    raw_kind = str(entry.get("kind") or "").strip().lower()
    if not raw_kind:
        if entry.get("preset") or entry.get("argv"):
            raw_kind = "command"
        elif entry.get("orca_target") or entry.get("orca_bot"):
            raw_kind = "orca"
        elif str(entry.get("slug") or "").strip().lower() == "inbox":
            raw_kind = "inbox"
        else:
            raw_kind = "orca"

    if raw_kind not in VALID_TARGET_KINDS:
        raise ConfigError(
            f"Invalid target kind {raw_kind!r} at entry #{index} in {source_label}; "
            f"expected one of {', '.join(VALID_TARGET_KINDS)}"
        )

    raw_preset = str(entry.get("preset") or "").strip().lower()
    raw_slug = str(
        entry.get("slug")
        or entry.get("name")
        or raw_preset
        or entry.get("display")
        or f"target-{index}"
    ).strip()

    if raw_kind == "orca":
        return _parse_bot_entry_dict(raw_slug, entry, used_slugs=used_slugs, index=index)

    clean_slug = _SLUG_CLEAN_RE.sub("-", raw_slug.lower()).strip("-_") or f"target-{index}"
    if clean_slug in used_slugs:
        clean_slug = _slugify_bot_name(clean_slug, used_slugs, index)
    else:
        used_slugs.add(clean_slug)

    raw_aliases = entry.get("aliases") or []
    if not isinstance(raw_aliases, (list, tuple)):
        raise ConfigError(f"Target {clean_slug!r} 'aliases' must be a list of strings")

    if raw_kind == "inbox":
        display = str(entry.get("display") or entry.get("name") or "Inbox Only").strip()
        alias_list: list[str] = []
        for item in (*raw_aliases, display, "clipboard"):
            s = str(item).strip()
            if s and s not in alias_list and s.lower() != clean_slug:
                alias_list.append(s)
        return BotTarget(
            slug=clean_slug,
            display=display or "Inbox Only",
            kind="inbox",
            aliases=tuple(alias_list),
        )

    # kind == "command"
    if raw_preset and raw_preset not in COMMAND_PRESETS:
        allowed = ", ".join(sorted(COMMAND_PRESETS))
        raise ConfigError(
            f"Unknown preset {raw_preset!r} on target {clean_slug!r} in {source_label}; "
            f"expected one of: {allowed}"
        )

    preset_meta = COMMAND_PRESETS.get(raw_preset, {})
    raw_mode = str(entry.get("mode") or preset_meta.get("default_mode") or "terminal").strip().lower()
    if raw_mode not in VALID_COMMAND_MODES:
        raise ConfigError(
            f"Invalid command mode {raw_mode!r} on target {clean_slug!r} in {source_label}; "
            f"expected 'terminal' or 'background'"
        )

    raw_argv = entry.get("argv")
    if raw_argv is not None:
        if (
            not isinstance(raw_argv, (list, tuple))
            or not raw_argv
            or not all(isinstance(part, str) and part != "" for part in raw_argv)
        ):
            raise ConfigError(
                f"Target {clean_slug!r} 'argv' in {source_label} must be a non-empty list of non-empty strings"
            )
        resolved_argv = tuple(str(part) for part in raw_argv)
    elif raw_preset:
        resolved_argv = resolve_preset_argv(raw_preset, raw_mode)
    else:
        raise ConfigError(
            f"Command target {clean_slug!r} in {source_label} requires either 'preset' "
            f"({', '.join(sorted(COMMAND_PRESETS))}) or an explicit 'argv' list"
        )

    default_disp = str(preset_meta.get("display") or clean_slug)
    display = str(entry.get("display") or entry.get("name") or default_disp).strip() or default_disp
    cwd = str(entry.get("cwd") or "").strip()

    cmd_aliases: list[str] = []
    for item in (*raw_aliases, display, raw_preset):
        s = str(item).strip()
        if s and s not in cmd_aliases and s.lower() != clean_slug:
            cmd_aliases.append(s)

    return BotTarget(
        slug=clean_slug,
        display=display,
        kind="command",
        preset=raw_preset,
        argv=resolved_argv,
        mode=raw_mode,
        cwd=cwd,
        aliases=tuple(cmd_aliases),
    )


def parse_targets_data(
    items: Sequence[dict[str, Any]],
    *,
    source_label: str = "config.toml",
) -> tuple[list[BotTarget], set[str]]:
    """Parse `[[targets]]` entries, returning `(enabled_targets, explicitly_disabled_slugs)`."""
    used_slugs: set[str] = set()
    parsed: list[BotTarget] = []
    disabled_slugs: set[str] = set()

    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"Invalid target entry at index {idx - 1} in {source_label}")
        if item.get("wxshare") is False or item.get("enabled") is False:
            raw_s = str(item.get("slug") or item.get("name") or "").strip().lower()
            if raw_s:
                disabled_slugs.add(raw_s)
            continue
        target = _parse_target_entry_dict(
            item,
            used_slugs=used_slugs,
            index=idx,
            source_label=source_label,
        )
        if target is not None:
            parsed.append(target)

    return parsed, disabled_slugs


def parse_bots_json_data(data: Any, *, source_label: str = "bots.json") -> list[BotTarget]:
    """Parse `bots.json` supporting `wxclaw` nested `bots` dict, flat dict, or list of objects."""
    used_slugs: set[str] = set()
    parsed: list[BotTarget] = []

    if isinstance(data, list):
        for idx, item in enumerate(data, start=1):
            if not isinstance(item, dict):
                raise ConfigError(f"Invalid bot entry at index {idx - 1} in {source_label}")
            seed = str(item.get("slug") or item.get("name") or item.get("display") or f"bot-{idx}")
            bt = _parse_bot_entry_dict(seed, item, used_slugs=used_slugs, index=idx)
            if bt is not None:
                parsed.append(bt)
        return parsed

    if not isinstance(data, dict):
        raise ConfigError(f"Expected JSON object or array in {source_label}")

    if isinstance(data.get("bots"), dict):
        entries_iter = list(data["bots"].items())
    elif isinstance(data.get("bots"), list):
        return parse_bots_json_data(data["bots"], source_label=source_label)
    else:
        entries_iter = [(k, v) for k, v in data.items() if k != "replace_defaults"]

    for idx, (raw_slug, raw_entry) in enumerate(entries_iter, start=1):
        if not isinstance(raw_entry, dict):
            continue
        bt = _parse_bot_entry_dict(str(raw_slug), raw_entry, used_slugs=used_slugs, index=idx)
        if bt is not None:
            parsed.append(bt)

    return parsed


def candidate_wxclaw_bots_files(home: Path | None = None) -> list[Path]:
    """Return ordered auto-discovery paths for `wxclaw`'s `bots.json`."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    candidates: list[Path] = [
        eff_home / ".config" / "wxclaw" / "bots.json",
    ]
    wxclaw_cfg = eff_home / ".config" / "wxclaw" / "config.toml"
    if wxclaw_cfg.is_file():
        try:
            parsed = tomllib.loads(wxclaw_cfg.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                nested = parsed.get("wxclaw") if isinstance(parsed.get("wxclaw"), dict) else {}
                raw_state = parsed.get("state_dir") or nested.get("state_dir")
                if isinstance(raw_state, str) and raw_state.strip():
                    custom_bots = expand_user_path(raw_state, home=eff_home) / "bots.json"
                    if custom_bots not in candidates:
                        candidates.append(custom_bots)
        except Exception:
            pass

    for fallback in (
        eff_home / ".local" / "share" / "wxclaw" / "bots.json",
        eff_home / ".config" / "wxshare" / "bots.json",
    ):
        if fallback not in candidates:
            candidates.append(fallback)
    return candidates


def parse_orca_bot_list_json(stdout: str) -> list[BotTarget]:
    """Parse `orca bot list --json` output into `BotTarget` items."""
    raw = (stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    bots_arr = result.get("bots") if isinstance(result, dict) else None
    if not isinstance(bots_arr, list):
        return []

    used_slugs: set[str] = set()
    targets: list[BotTarget] = []
    for idx, entry in enumerate(bots_arr, start=1):
        if not isinstance(entry, dict):
            continue
        if entry.get("paused") is True:
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        slug = _slugify_bot_name(name, used_slugs, idx)
        agent = str(entry.get("agent") or "").strip()
        bot_id = str(entry.get("id") or "").strip()
        aliases = tuple(x for x in (name, f"bot:{name}", bot_id) if x and x.lower() != slug)
        targets.append(
            BotTarget(
                slug=slug,
                display=name,
                orca_target=f"bot:{name}",
                orca_bot_name=name,
                kind="orca",
                agent=agent,
                aliases=aliases,
            )
        )
    return targets


def scan_local_orca_bot_dirs(bots_root: Path | None = None, *, home: Path | None = None) -> list[BotTarget]:
    """Fallback scan of `~/.orca/bots/*/bot.json` when the Orca daemon CLI is offline."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    root = Path(bots_root).expanduser() if bots_root is not None else (eff_home / ".orca" / "bots")
    if not root.is_dir():
        return []

    used_slugs: set[str] = set()
    targets: list[BotTarget] = []
    for idx, child in enumerate(sorted(root.iterdir(), key=lambda p: p.name), start=1):
        if not child.is_dir():
            continue
        bot_json = child / "bot.json"
        if not bot_json.is_file():
            continue
        try:
            cfg = json.loads(bot_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(cfg, dict):
            continue
        name = str(cfg.get("name") or child.name).strip()
        if not name:
            continue
        seed = child.name if re.match(r"^[A-Za-z0-9_-]+$", child.name) else name
        slug = _slugify_bot_name(seed, used_slugs, idx)
        agent = str(cfg.get("agent") or "").strip()
        bot_id = str(cfg.get("id") or "").strip()
        aliases = tuple(x for x in (name, f"bot:{name}", child.name, bot_id) if x and x.lower() != slug)
        targets.append(
            BotTarget(
                slug=slug,
                display=name,
                orca_target=f"bot:{name}",
                orca_bot_name=name,
                kind="orca",
                agent=agent,
                worktree=f"path:{child}",
                aliases=aliases,
            )
        )
    return targets


def _find_matching_target_slug(targets: Sequence[BotTarget], token: str) -> str | None:
    tok = (token or "").strip()
    if not tok:
        return None
    low = tok.lower()
    for t in targets:
        if (
            t.slug == low
            or t.display.lower() == low
            or (t.orca_target and t.orca_target.lower() == low)
            or (t.orca_bot_name and t.orca_bot_name.lower() == low)
        ):
            return t.slug
        if any(a.lower() == low for a in t.aliases):
            return t.slug
    return None


def _pick_default_bot_slug(
    bots: Sequence[BotTarget],
    *,
    config_default: str,
    last_used_slug: str,
) -> str:
    if not bots:
        return FALLBACK_BOT.slug

    for candidate in (last_used_slug, config_default):
        matched = _find_matching_target_slug(bots, candidate)
        if matched:
            return matched

    for b in bots:
        if b.kind != "inbox":
            return b.slug
    return bots[0].slug


def _discover_real_orca_bots(
    cfg: WxshareConfig,
    *,
    eff_home: Path,
    orca_bin: Path | None,
    bots_root: Path | None,
    runner: Any,
) -> tuple[list[BotTarget], str, str]:
    """Discover real configured/live Orca bots without synthesizing a dummy fallback."""
    # 1. Inline [[bots]] in config.toml
    if cfg.inline_bots:
        parsed_inline = parse_bots_json_data(list(cfg.inline_bots), source_label=str(cfg.config_path))
        if parsed_inline:
            return parsed_inline, "inline_config", str(cfg.config_path)

    # 2. Explicitly configured `bots_file`
    if cfg.bots_file is not None:
        if not cfg.bots_file.is_file():
            raise ConfigError(f"Configured bots_file does not exist: {cfg.bots_file}")
        try:
            raw_json = json.loads(cfg.bots_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Failed to parse bots_file {cfg.bots_file}: {exc}") from exc
        parsed_explicit = parse_bots_json_data(raw_json, source_label=str(cfg.bots_file))
        if not parsed_explicit:
            raise ConfigError(f"Configured bots_file {cfg.bots_file} defines zero enabled bots")
        return parsed_explicit, "bots_file", str(cfg.bots_file)

    # 3. Auto-detected wxclaw `bots.json`
    for cand_path in candidate_wxclaw_bots_files(eff_home):
        if not cand_path.is_file():
            continue
        try:
            raw_json = json.loads(cand_path.read_text(encoding="utf-8"))
            parsed_auto = parse_bots_json_data(raw_json, source_label=str(cand_path))
            if parsed_auto:
                return parsed_auto, "wxclaw_auto", str(cand_path)
        except (OSError, json.JSONDecodeError, ConfigError):
            continue

    # 4. Live `orca bot list --json`
    eff_orca = Path(orca_bin) if orca_bin is not None else cfg.orca_bin
    if eff_orca.is_file() and os.access(eff_orca, os.X_OK):
        try:
            proc = runner(
                [str(eff_orca), "bot", "list", "--json"],
                env=build_clean_orca_env(eff_home),
                capture_output=True,
                text=True,
                check=False,
                timeout=8,
            )
            if getattr(proc, "returncode", 1) == 0:
                live_bots = parse_orca_bot_list_json(getattr(proc, "stdout", "") or "")
                if live_bots:
                    return live_bots, "orca_bot_list", f"{eff_orca} bot list --json"
        except Exception:
            pass

    # 5. Offline `~/.orca/bots/*/bot.json` directory scan
    local_dir_bots = scan_local_orca_bot_dirs(bots_root, home=eff_home)
    if local_dir_bots:
        eff_root = bots_root if bots_root is not None else (eff_home / ".orca" / "bots")
        return local_dir_bots, "orca_bot_dirs", str(eff_root)

    return [], "none", "no Orca bots discovered"


def discover_bots(
    config: WxshareConfig | None = None,
    *,
    home: Path | None = None,
    orca_bin: Path | None = None,
    bots_root: Path | None = None,
    runner: Any = subprocess.run,
) -> BotDiscoveryResult:
    """Discover available Orca bots dynamically (backward-compatible API)."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    cfg = config if config is not None else load_config(home=eff_home)
    prefs = load_prefs(cfg.state_dir)
    last_used = str(prefs.get("last_bot") or "").strip()

    real_orca, source, detail = _discover_real_orca_bots(
        cfg,
        eff_home=eff_home,
        orca_bin=orca_bin,
        bots_root=bots_root,
        runner=runner,
    )
    if real_orca:
        return BotDiscoveryResult(
            bots=tuple(real_orca),
            source=source,
            source_detail=detail,
            default_bot=_pick_default_bot_slug(
                real_orca, config_default=cfg.default_bot, last_used_slug=last_used
            ),
        )

    return BotDiscoveryResult(
        bots=(FALLBACK_BOT,),
        source="fallback_default",
        source_detail="built-in generic default",
        default_bot=FALLBACK_BOT.slug,
    )


def discover_targets(
    config: WxshareConfig | None = None,
    *,
    home: Path | None = None,
    orca_bin: Path | None = None,
    bots_root: Path | None = None,
    runner: Any = subprocess.run,
) -> TargetDiscoveryResult:
    """Discover unified multi-agent targets (`[[targets]]` + Orca bots + built-in `inbox` fallback)."""
    eff_home = (home if home is not None else Path.home()).expanduser()
    cfg = config if config is not None else load_config(home=eff_home)
    prefs = load_prefs(cfg.state_dir)
    last_used = str(prefs.get("last_bot") or "").strip()

    explicit_targets: list[BotTarget] = []
    disabled_slugs: set[str] = set()
    if cfg.inline_targets:
        explicit_targets, disabled_slugs = parse_targets_data(
            cfg.inline_targets,
            source_label=str(cfg.config_path),
        )

    seen_slugs = {t.slug for t in explicit_targets} | disabled_slugs
    seen_orca_names = {
        t.orca_bot_name.lower() for t in explicit_targets if t.kind == "orca" and t.orca_bot_name
    }

    combined: list[BotTarget] = list(explicit_targets)
    orca_source = "disabled"
    orca_detail = "auto_discover_orca = false"
    orca_added = 0

    if cfg.auto_discover_orca:
        real_orca, orca_source, orca_detail = _discover_real_orca_bots(
            cfg,
            eff_home=eff_home,
            orca_bin=orca_bin,
            bots_root=bots_root,
            runner=runner,
        )
        for ob in real_orca:
            if ob.slug in seen_slugs:
                continue
            if ob.orca_bot_name and ob.orca_bot_name.lower() in seen_orca_names:
                continue
            seen_slugs.add(ob.slug)
            if ob.orca_bot_name:
                seen_orca_names.add(ob.orca_bot_name.lower())
            combined.append(ob)
            orca_added += 1

    if BUILTIN_INBOX_TARGET.slug not in seen_slugs:
        combined.append(BUILTIN_INBOX_TARGET)

    if not combined:
        combined.append(BUILTIN_INBOX_TARGET)

    default_slug = _pick_default_bot_slug(
        combined,
        config_default=cfg.default_target,
        last_used_slug=last_used,
    )

    return TargetDiscoveryResult(
        targets=tuple(combined),
        orca_source=orca_source,
        orca_source_detail=orca_detail,
        default_target=default_slug,
        explicit_target_count=len(explicit_targets),
        orca_target_count=sum(1 for t in combined if t.kind == "orca"),
    )


def resolve_legacy_bot(slug: str, cfg: WxshareConfig, discovery: TargetDiscoveryResult) -> BotTarget:
    """Old hosts send fixed keys. Never interpret a key as an alias, command or fallback."""
    configured = discovery.targets
    if discovery.orca_source not in ("inline_config", "bots_file", "wxclaw_auto"):
        configured = configured[:discovery.explicit_target_count]
    if slug in cfg.legacy_bot_slugs:
        for target in configured:
            if target.kind == "orca" and target.slug == slug:
                return target
    raise ConfigError("Legacy share requires a matching extension ID and enabled Orca bot slug")


def resolve_target(
    target_token: str | None,
    discovery: TargetDiscoveryResult,
) -> BotTarget:
    """Resolve a target slug, display name, alias, `inbox`, or ad-hoc `bot:<name>`."""
    token = (target_token or "").strip()
    if not token:
        token = discovery.default_target

    matched_slug = _find_matching_target_slug(discovery.targets, token)
    if matched_slug is not None:
        for cand in discovery.targets:
            if cand.slug == matched_slug:
                return cand

    low = token.lower()
    if low == "inbox":
        return BUILTIN_INBOX_TARGET

    if token.startswith("bot:") and len(token) > 4:
        bot_name = token[4:].strip()
        return BotTarget(
            slug=_slugify_bot_name(bot_name, set(), 1),
            display=bot_name,
            orca_target=f"bot:{bot_name}",
            orca_bot_name=bot_name,
            kind="orca",
        )

    allowed = ", ".join(f"{t.slug} [{t.kind}]" for t in discovery.targets)
    raise ValueError(f"Unknown target {token!r}; available targets: {allowed}")


def resolve_bot_target(
    bot: str | None,
    discovery: BotDiscoveryResult | TargetDiscoveryResult,
) -> BotTarget:
    """Backward-compatible resolver accepting either `BotDiscoveryResult` or `TargetDiscoveryResult`."""
    if isinstance(discovery, TargetDiscoveryResult):
        return resolve_target(bot, discovery)

    token = (bot or "").strip()
    if not token:
        token = discovery.default_bot

    matched_slug = _find_matching_target_slug(discovery.bots, token)
    if matched_slug is not None:
        for cand in discovery.bots:
            if cand.slug == matched_slug:
                return cand

    if token.lower() == "inbox":
        return BUILTIN_INBOX_TARGET

    if token.startswith("bot:") and len(token) > 4:
        bot_name = token[4:].strip()
        return BotTarget(
            slug=_slugify_bot_name(bot_name, set(), 1),
            display=bot_name,
            orca_target=f"bot:{bot_name}",
            orca_bot_name=bot_name,
            kind="orca",
        )

    allowed = ", ".join(f"{b.slug} ({b.orca_target})" for b in discovery.bots)
    raise ValueError(f"Unknown target bot {token!r}; available bots: {allowed}")
