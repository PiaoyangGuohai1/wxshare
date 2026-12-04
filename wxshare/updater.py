"""Self-updater (`wxshare update`) supporting `--check`, editable git checkouts, and `uv tool` installs."""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from wxshare import __version__
from wxshare.config import WxshareConfig, load_config
from wxshare.installer import normalize_dest_app_path, read_app_bundle_id

DEFAULT_GITHUB_REPO = "PiaoyangGuohai1/wxshare"
DEFAULT_REPO_URL = f"https://github.com/{DEFAULT_GITHUB_REPO}"
DEFAULT_GITHUB_API_BASE = "https://api.github.com"
DEFAULT_HTTP_TIMEOUT = 10.0
_MAX_API_RESPONSE_BYTES = 2 * 1024 * 1024

_REF_ALLOWED_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_VERSION_PARSE_RE = re.compile(r"^(?:wxshare[-_])?[vV]?(\d+(?:\.\d+)*)(.*)$")
_INIT_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


class UpdaterError(RuntimeError):
    """Raised when `wxshare update` fails validation, network check, upgrade, or post-update sync."""

    def __init__(self, message: str, *, fallback_commands: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.fallback_commands = fallback_commands


def _default_source_root() -> Path:
    return Path(__file__).resolve().parents[1]


def build_user_agent(version: str = __version__, repo_slug: str = DEFAULT_GITHUB_REPO) -> str:
    """Return a clean, identifiable HTTP User-Agent header for GitHub API requests."""
    return f"wxshare/{version} (+https://github.com/{repo_slug})"


def validate_git_ref(ref: str | None) -> str | None:
    """Validate optional `--ref <tag|branch>` and block option/path injection."""
    if ref is None:
        return None
    cleaned = ref.strip()
    if not cleaned:
        return None
    if (
        cleaned.startswith("-")
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or cleaned.endswith(".")
        or cleaned.endswith(".lock")
        or ".." in cleaned
        or "@{" in cleaned
        or "//" in cleaned
        or not _REF_ALLOWED_RE.match(cleaned)
    ):
        raise UpdaterError(
            f"Invalid git ref {ref!r}; expected a clean tag or branch name (e.g. 'v0.2.0' or 'main')."
        )
    return cleaned


def normalize_version_tag(raw: str) -> str:
    """Normalize a version or release tag such as `'v0.2.0'` into `'0.2.0'`."""
    cleaned = (raw or "").strip()
    m = _VERSION_PARSE_RE.match(cleaned)
    if m:
        core, suffix = m.groups()
        return f"{core}{suffix}"
    if cleaned.startswith(("v", "V")) and len(cleaned) > 1:
        return cleaned[1:]
    return cleaned


def compare_versions(local_version: str, remote_version: str) -> int:
    """Compare two version strings; return `-1` if local < remote, `0` if equal, `1` if local > remote."""
    norm_local = normalize_version_tag(local_version)
    norm_remote = normalize_version_tag(remote_version)
    if norm_local == norm_remote:
        return 0

    m_local = _VERSION_PARSE_RE.match(norm_local)
    m_remote = _VERSION_PARSE_RE.match(norm_remote)
    if not m_local or not m_remote:
        return -1 if norm_local < norm_remote else 1

    nums_local = [int(p) for p in m_local.group(1).split(".")]
    nums_remote = [int(p) for p in m_remote.group(1).split(".")]
    max_len = max(len(nums_local), len(nums_remote))
    nums_local.extend([0] * (max_len - len(nums_local)))
    nums_remote.extend([0] * (max_len - len(nums_remote)))

    if nums_local != nums_remote:
        return -1 if nums_local < nums_remote else 1

    suf_local = m_local.group(2).strip().lstrip("-._")
    suf_remote = m_remote.group(2).strip().lstrip("-._")
    if suf_local == suf_remote:
        return 0
    # Final release (empty suffix) sorts higher than pre-release suffix (e.g. rc1, beta1)
    if not suf_local and suf_remote:
        return 1
    if suf_local and not suf_remote:
        return -1
    return -1 if suf_local < suf_remote else 1


def detect_install_mode(source_root: Path | None = None) -> tuple[str, Path]:
    """Detect `'editable'` (when `<source_root>/.git` exists) vs `'packaged'` install."""
    eff_root = (source_root if source_root is not None else _default_source_root()).resolve()
    if (eff_root / ".git").exists():
        return "editable", eff_root
    return "packaged", eff_root


def _read_pep610_commit_id() -> str | None:
    """Read installed VCS commit SHA from PEP 610 `direct_url.json` when installed from git."""
    try:
        dist = importlib.metadata.distribution("wxshare")
        raw = dist.read_text("direct_url.json")
        if not raw:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None
        vcs_info = parsed.get("vcs_info")
        if isinstance(vcs_info, dict):
            cid = str(vcs_info.get("commit_id") or "").strip()
            if cid:
                return cid
    except Exception:
        return None
    return None


def _git_rev_parse(
    repo_root: Path,
    args: list[str],
    *,
    git_bin: str,
    runner: Any,
    env: Mapping[str, str] | None = None,
) -> str | None:
    try:
        proc = runner(
            [git_bin, "-C", str(repo_root), "rev-parse", *args],
            env=dict(env) if env is not None else None,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if getattr(proc, "returncode", 1) == 0:
            out = (getattr(proc, "stdout", "") or "").strip()
            return out or None
    except Exception:
        return None
    return None


def _read_version_from_source_root(repo_root: Path, fallback: str) -> str:
    init_py = repo_root / "wxshare" / "__init__.py"
    if not init_py.is_file():
        return fallback
    try:
        m = _INIT_VERSION_RE.search(init_py.read_text(encoding="utf-8"))
        if m and m.group(1).strip():
            return m.group(1).strip()
    except OSError:
        pass
    return fallback


def _fetch_github_json(
    url: str,
    *,
    timeout: float,
    user_agent: str,
    urlopen: Any,
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": user_agent,
        },
        method="GET",
    )
    with urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read(_MAX_API_RESPONSE_BYTES + 1)
    if len(raw_bytes) > _MAX_API_RESPONSE_BYTES:
        raise UpdaterError(f"GitHub API response exceeded {_MAX_API_RESPONSE_BYTES} bytes: {url}")
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdaterError(f"Invalid JSON from GitHub API ({url}): {exc}") from exc
    if not isinstance(parsed, dict):
        raise UpdaterError(f"Expected JSON object from GitHub API ({url}).")
    return parsed


def check_for_updates(
    *,
    ref: str | None = None,
    current_version: str = __version__,
    source_root: Path | None = None,
    local_commit: str | None = None,
    repo_slug: str = DEFAULT_GITHUB_REPO,
    repo_url: str = DEFAULT_REPO_URL,
    api_base: str = DEFAULT_GITHUB_API_BASE,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    urlopen: Any = None,
    runner: Any = None,
    which: Any = None,
) -> dict[str, Any]:
    """Query GitHub (`releases/latest`, falling back to `commits/main` on 404) without mutating local state."""
    eff_urlopen = urllib.request.urlopen if urlopen is None else urlopen
    eff_runner = subprocess.run if runner is None else runner
    eff_which = shutil.which if which is None else which

    clean_ref = validate_git_ref(ref)
    if timeout <= 0:
        raise UpdaterError("HTTP timeout must be positive.")

    install_mode, eff_root = detect_install_mode(source_root)
    git_bin = eff_which("git")
    eff_local_commit = local_commit
    local_branch: str | None = None

    if install_mode == "editable" and git_bin:
        if eff_local_commit is None:
            eff_local_commit = _git_rev_parse(eff_root, ["HEAD"], git_bin=git_bin, runner=eff_runner)
        local_branch = _git_rev_parse(
            eff_root,
            ["--abbrev-ref", "HEAD"],
            git_bin=git_bin,
            runner=eff_runner,
        )
    elif install_mode == "packaged" and eff_local_commit is None and source_root is None:
        eff_local_commit = _read_pep610_commit_id()

    ua = build_user_agent(version=current_version, repo_slug=repo_slug)
    api_prefix = f"{api_base.rstrip('/')}/repos/{repo_slug}"

    release_data: dict[str, Any] | None = None
    commit_data: dict[str, Any] | None = None
    commit_ref = clean_ref or "main"

    if clean_ref is None:
        latest_url = f"{api_prefix}/releases/latest"
        try:
            candidate = _fetch_github_json(
                latest_url,
                timeout=timeout,
                user_agent=ua,
                urlopen=eff_urlopen,
            )
            if str(candidate.get("tag_name") or "").strip():
                release_data = candidate
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise UpdaterError(
                    f"GitHub API request failed (HTTP {exc.code}) for {latest_url}: {exc.reason}"
                ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpdaterError(f"Failed to reach GitHub API ({latest_url}): {exc}") from exc

    if release_data is not None:
        latest_tag = str(release_data.get("tag_name") or "").strip()
        latest_version = normalize_version_tag(latest_tag)
        cmp_val = compare_versions(current_version, latest_tag)
        update_available: bool | None = cmp_val < 0
        up_to_date: bool | None = cmp_val >= 0
        return {
            "ok": True,
            "action": "check",
            "repo": repo_slug,
            "repo_url": repo_url,
            "install_mode": install_mode,
            "source_dir": str(eff_root),
            "installed_version": current_version,
            "local_commit": eff_local_commit,
            "local_branch": local_branch,
            "ref": None,
            "remote_source": "github_release",
            "latest_version": latest_version,
            "latest_tag": latest_tag,
            "remote_commit": None,
            "remote_url": str(release_data.get("html_url") or repo_url),
            "published_at": str(release_data.get("published_at") or "") or None,
            "comparison": "version",
            "update_available": update_available,
            "up_to_date": up_to_date,
        }

    encoded_ref = urllib.parse.quote(commit_ref, safe="")
    commits_url = f"{api_prefix}/commits/{encoded_ref}"
    try:
        commit_data = _fetch_github_json(
            commits_url,
            timeout=timeout,
            user_agent=ua,
            urlopen=eff_urlopen,
        )
    except urllib.error.HTTPError as exc:
        raise UpdaterError(
            f"GitHub API request failed (HTTP {exc.code}) for {commits_url}: {exc.reason}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdaterError(f"Failed to reach GitHub API ({commits_url}): {exc}") from exc

    remote_sha = str(commit_data.get("sha") or "").strip()
    if not remote_sha:
        raise UpdaterError(f"GitHub commits API response missing 'sha' ({commits_url}).")

    commit_meta = commit_data.get("commit") if isinstance(commit_data.get("commit"), dict) else {}
    committer_meta = (
        commit_meta.get("committer") if isinstance(commit_meta.get("committer"), dict) else {}
    )
    committed_at = str(committer_meta.get("date") or "") or None

    if eff_local_commit:
        r_low = remote_sha.lower()
        l_low = eff_local_commit.lower()
        same_commit = (r_low == l_low) or r_low.startswith(l_low) or l_low.startswith(r_low)
        update_available = not same_commit
        up_to_date = same_commit
        comparison = "commit_sha"
    else:
        update_available = None
        up_to_date = None
        comparison = "unknown_local_commit"

    return {
        "ok": True,
        "action": "check",
        "repo": repo_slug,
        "repo_url": repo_url,
        "install_mode": install_mode,
        "source_dir": str(eff_root),
        "installed_version": current_version,
        "local_commit": eff_local_commit,
        "local_branch": local_branch,
        "ref": commit_ref,
        "remote_source": "github_commit",
        "latest_version": None,
        "latest_tag": None,
        "remote_commit": remote_sha,
        "remote_url": str(commit_data.get("html_url") or repo_url),
        "published_at": committed_at,
        "comparison": comparison,
        "update_available": update_available,
        "up_to_date": up_to_date,
    }


def build_packaged_git_spec(repo_url: str = DEFAULT_REPO_URL, ref: str | None = None) -> str:
    """Construct `git+https://github.com/PiaoyangGuohai1/wxshare[@ref]` install target."""
    clean_ref = validate_git_ref(ref)
    base = f"git+{repo_url.rstrip('/')}"
    return f"{base}@{clean_ref}" if clean_ref else base


def _resolve_post_update_cli_cmd(
    *,
    install_mode: str,
    home: Path,
    which: Any,
) -> list[str]:
    env_bin = os.environ.get("WXSHARE_BIN", "").strip()
    if env_bin and os.access(env_bin, os.X_OK):
        return [env_bin]

    if install_mode == "editable":
        argv0 = Path(sys.argv[0]).expanduser()
        if argv0.name == "wxshare" and argv0.is_file() and os.access(argv0, os.X_OK):
            return [str(argv0.resolve())]
        sibling_bin = Path(sys.executable).parent / "wxshare"
        if sibling_bin.is_file() and os.access(sibling_bin, os.X_OK):
            return [str(sibling_bin)]
        return [sys.executable, "-m", "wxshare"]

    which_bin = which("wxshare")
    if which_bin:
        return [which_bin]
    local_bin = home / ".local" / "bin" / "wxshare"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return [str(local_bin)]
    return [sys.executable, "-m", "wxshare"]


def _probe_upgraded_cli_version(
    cli_cmd: list[str],
    *,
    fallback: str,
    runner: Any,
    env: Mapping[str, str],
) -> str:
    try:
        proc = runner(
            [*cli_cmd, "--version"],
            env=dict(env),
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if getattr(proc, "returncode", 1) == 0:
            raw = (getattr(proc, "stdout", "") or "").strip()
            if raw:
                parts = raw.split()
                return parts[-1]
    except Exception:
        pass
    return fallback


def _build_subprocess_env(home: Path, environ: Mapping[str, str] | None) -> dict[str, str]:
    base = dict(os.environ if environ is None else environ)
    base["HOME"] = str(home)
    for inherited_orca in ("ORCA_SESSION_ID", "ORCA_AGENT_SESSION_ID", "ORCA_TERMINAL_HANDLE"):
        base.pop(inherited_orca, None)
    return base


def run_update(
    *,
    config: WxshareConfig | None = None,
    config_arg: str = "",
    ref: str | None = None,
    no_post: bool = False,
    current_version: str = __version__,
    source_root: Path | None = None,
    repo_slug: str = DEFAULT_GITHUB_REPO,
    repo_url: str = DEFAULT_REPO_URL,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    runner: Any = None,
    which: Any = None,
) -> dict[str, Any]:
    """Upgrade `wxshare` cleanly and run conditional post-update `install` + `doctor` without touching user config/state."""
    eff_runner = subprocess.run if runner is None else runner
    eff_which = shutil.which if which is None else which
    eff_home = (home if home is not None else Path.home()).expanduser()
    cfg = config if config is not None else load_config(config_arg or None, environ=environ, home=eff_home)

    clean_ref = validate_git_ref(ref)
    install_mode, eff_root = detect_install_mode(source_root)
    sub_env = _build_subprocess_env(eff_home, environ)

    previous_version = current_version
    updated_version = current_version
    previous_commit: str | None = None
    current_commit: str | None = None
    update_cmd: list[str]
    guidance: str | None = None
    manual_checkout_pending = False

    if install_mode == "editable":
        git_bin = eff_which("git")
        if not git_bin:
            raise UpdaterError("`git` CLI not found in PATH; cannot update editable git checkout.")

        previous_commit = _git_rev_parse(eff_root, ["HEAD"], git_bin=git_bin, runner=eff_runner, env=sub_env)

        status_proc = eff_runner(
            [git_bin, "-C", str(eff_root), "status", "--porcelain"],
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if getattr(status_proc, "returncode", 1) != 0:
            detail = (getattr(status_proc, "stderr", "") or getattr(status_proc, "stdout", "") or "").strip()
            raise UpdaterError(
                f"Failed to inspect git status at {eff_root} (exit {status_proc.returncode}): {detail}"
            )
        dirty_lines = (getattr(status_proc, "stdout", "") or "").strip()
        if dirty_lines:
            raise UpdaterError(
                f"Refusing to update dirty git checkout at {eff_root}: working tree has uncommitted or "
                "untracked changes (`git status --porcelain` is non-empty). Commit, stash, or clean first."
            )

        if clean_ref is not None:
            update_cmd = [git_bin, "-C", str(eff_root), "fetch", "--tags", "origin"]
            fetch_proc = eff_runner(
                update_cmd,
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            if getattr(fetch_proc, "returncode", 1) != 0:
                detail = (getattr(fetch_proc, "stderr", "") or getattr(fetch_proc, "stdout", "") or "").strip()
                raise UpdaterError(
                    f"`git fetch --tags origin` failed in {eff_root} (exit {fetch_proc.returncode}): {detail}"
                )
            current_commit = previous_commit
            manual_checkout_pending = True
            guidance = (
                f"Fetched tags and refs from origin without switching branches in editable checkout {eff_root}. "
                f"To switch to {clean_ref!r}, run: git -C {eff_root} checkout {clean_ref} "
                "(then run `wxshare install` if OrcaWeChatShare.app is installed)."
            )
        else:
            update_cmd = [git_bin, "-C", str(eff_root), "pull", "--ff-only"]
            pull_proc = eff_runner(
                update_cmd,
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            if getattr(pull_proc, "returncode", 1) != 0:
                detail = (getattr(pull_proc, "stderr", "") or getattr(pull_proc, "stdout", "") or "").strip()
                raise UpdaterError(
                    f"`git pull --ff-only` failed in {eff_root} (exit {pull_proc.returncode}): {detail}"
                )
            current_commit = _git_rev_parse(eff_root, ["HEAD"], git_bin=git_bin, runner=eff_runner, env=sub_env)
            updated_version = _read_version_from_source_root(eff_root, fallback=previous_version)
    else:
        pkg_spec = build_packaged_git_spec(repo_url=repo_url, ref=clean_ref)
        uv_bin = eff_which("uv")
        if not uv_bin:
            pipx_cmd = f"pipx install --force {pkg_spec}"
            pip_cmd = f"python3 -m pip install --upgrade {pkg_spec}"
            raise UpdaterError(
                "`uv` CLI not found in PATH. Install `uv` (`brew install uv`) or upgrade manually with:\n"
                f"  {pipx_cmd}\n"
                f"  {pip_cmd}",
                fallback_commands=(pipx_cmd, pip_cmd),
            )
        update_cmd = [uv_bin, "tool", "install", "--force", pkg_spec]
        uv_proc = eff_runner(
            update_cmd,
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        if getattr(uv_proc, "returncode", 1) != 0:
            detail = (getattr(uv_proc, "stderr", "") or getattr(uv_proc, "stdout", "") or "").strip()
            raise UpdaterError(
                f"`uv tool install --force {pkg_spec}` failed (exit {uv_proc.returncode}): {detail}"
            )

    app_path = normalize_dest_app_path(cfg.app_install_path)
    if app_path.is_symlink():
        raise UpdaterError(f"Refusing post-update check on symlinked app path: {app_path}")
    app_exists = app_path.is_dir()

    post_info: dict[str, Any] = {
        "enabled": not no_post,
        "skipped": False,
        "reason": None,
        "app_path": str(app_path),
        "app_exists": app_exists,
        "app_reinstalled": False,
        "install_result": None,
        "doctor_ran": False,
        "doctor_healthy": None,
        "doctor": None,
    }

    cli_cmd = _resolve_post_update_cli_cmd(install_mode=install_mode, home=eff_home, which=eff_which)
    if install_mode == "packaged":
        updated_version = _probe_upgraded_cli_version(
            cli_cmd,
            fallback=previous_version,
            runner=eff_runner,
            env=sub_env,
        )

    if no_post:
        post_info["skipped"] = True
        post_info["reason"] = "no_post"
    elif manual_checkout_pending:
        post_info["skipped"] = True
        post_info["reason"] = "manual_checkout_required"
    else:
        cfg_cli_args = ["--config", str(cfg.config_path)] if str(config_arg or "").strip() else []
        if app_exists:
            existing_bid = read_app_bundle_id(app_path)
            if existing_bid is not None and existing_bid != cfg.host_bundle_id:
                raise UpdaterError(
                    f"Refusing post-update rebuild of {app_path}: existing bundle ID is {existing_bid!r} "
                    f"(expected {cfg.host_bundle_id!r})."
                )
            inst_cmd = [*cli_cmd, "install", *cfg_cli_args, "--json"]
            inst_proc = eff_runner(
                inst_cmd,
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=240,
            )
            if getattr(inst_proc, "returncode", 1) != 0:
                detail = (getattr(inst_proc, "stderr", "") or getattr(inst_proc, "stdout", "") or "").strip()
                raise UpdaterError(
                    f"Post-update `wxshare install` failed (exit {inst_proc.returncode}): {detail}"
                )
            raw_inst_out = (getattr(inst_proc, "stdout", "") or "").strip()
            if raw_inst_out:
                try:
                    parsed_inst = json.loads(raw_inst_out)
                    if isinstance(parsed_inst, dict):
                        post_info["install_result"] = parsed_inst
                except json.JSONDecodeError:
                    pass
            post_info["app_reinstalled"] = True

        doc_cmd = [*cli_cmd, "doctor", *cfg_cli_args, "--json"]
        doc_proc = eff_runner(
            doc_cmd,
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        raw_doc_out = (getattr(doc_proc, "stdout", "") or "").strip()
        parsed_doc: dict[str, Any] | None = None
        if raw_doc_out:
            try:
                cand_doc = json.loads(raw_doc_out)
                if isinstance(cand_doc, dict):
                    parsed_doc = cand_doc
            except json.JSONDecodeError:
                parsed_doc = None

        if parsed_doc is None and getattr(doc_proc, "returncode", 1) != 0:
            detail = (getattr(doc_proc, "stderr", "") or raw_doc_out).strip()
            raise UpdaterError(
                f"Post-update `wxshare doctor` failed (exit {doc_proc.returncode}): {detail}"
            )

        post_info["doctor_ran"] = True
        if parsed_doc is not None:
            post_info["doctor"] = parsed_doc
            post_info["doctor_healthy"] = bool(parsed_doc.get("healthy"))
        else:
            post_info["doctor_healthy"] = getattr(doc_proc, "returncode", 1) == 0

    return {
        "ok": True,
        "action": "fetch_ref" if manual_checkout_pending else "update",
        "repo": repo_slug,
        "repo_url": repo_url,
        "install_mode": install_mode,
        "source_dir": str(eff_root),
        "ref": clean_ref,
        "previous_version": previous_version,
        "current_version": updated_version,
        "previous_commit": previous_commit,
        "current_commit": current_commit,
        "update_command": update_cmd,
        "guidance": guidance,
        "post_update": post_info,
    }
