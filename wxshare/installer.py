"""Build, sign, install, register, and cleanly uninstall `OrcaWeChatShare.app` + `SendToOrca.appex`."""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from wxshare import __version__
from wxshare.config import (
    DEFAULT_EXTENSION_NAME,
    WxshareConfig,
    load_config,
    validate_bundle_id_prefix,
)

LSREGISTER_PATH = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)

SHARE_ACTIVATION_RULE = """SUBQUERY (
    extensionItems,
    $extensionItem,
    SUBQUERY (
        $extensionItem.attachments,
        $attachment,
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.zip-archive" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "com.pkware.zip-archive" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.file-url" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.url" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.plain-text" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.image" ||
        ANY $attachment.registeredTypeIdentifiers UTI-CONFORMS-TO "public.data"
    ).@count >= 1
).@count >= 1"""


class InstallerError(RuntimeError):
    """Raised when building, signing, or registering the macOS app bundle fails."""


class InstallerSafetyError(InstallerError):
    """Raised when a bundle-ID or symlink safety check blocks overwriting or deleting a path."""


def locate_macos_sources() -> Path:
    """Locate `macos/` Swift sources in either an installed wheel (`wxshare/_macos`) or repo root."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = (
        pkg_dir / "_macos",
        pkg_dir.parent / "macos",
    )
    for cand in candidates:
        if (cand / "HostApp" / "main.swift").is_file() and (
            cand / "ShareExtension" / "ShareViewController.swift"
        ).is_file():
            return cand
    raise InstallerError(
        "Unable to locate macOS Swift sources (`HostApp/main.swift`, `ShareExtension/ShareViewController.swift`)."
    )


def normalize_dest_app_path(raw_dest: Path | str) -> Path:
    """Accept either `/path/to/CustomName.app` or a parent directory `/path/to/dir`."""
    expanded = Path(raw_dest).expanduser()
    if expanded.suffix == ".app":
        return expanded
    return expanded / "OrcaWeChatShare.app"


def resolve_wxshare_cli_path(home: Path | None = None) -> str:
    eff_home = (home if home is not None else Path.home()).expanduser()
    env_bin = os.environ.get("WXSHARE_BIN", "").strip()
    if env_bin and os.access(env_bin, os.X_OK):
        return env_bin
    which_bin = shutil.which("wxshare")
    if which_bin:
        return which_bin
    argv0 = Path(sys.argv[0]).expanduser()
    if argv0.name == "wxshare" and argv0.is_file() and os.access(argv0, os.X_OK):
        return str(argv0.resolve())
    return str(eff_home / ".local" / "bin" / "wxshare")


def read_app_bundle_id(app_path: Path) -> str | None:
    """Read `CFBundleIdentifier` from `<app_path>/Contents/Info.plist`, or None if missing/invalid."""
    info_plist = app_path / "Contents" / "Info.plist"
    if not info_plist.is_file():
        return None
    try:
        data = plistlib.loads(info_plist.read_bytes())
        if isinstance(data, dict):
            bid = data.get("CFBundleIdentifier")
            if isinstance(bid, str) and bid.strip():
                return bid.strip()
    except Exception:
        return None
    return None


def resolve_macos_sdk(*, swiftc_bin: str = "/usr/bin/swiftc", runner: Any = subprocess.run) -> Path:
    """Select a macOS SDK verified compatible with `swiftc` via a fast `import AppKit` typecheck probe."""
    candidates: list[Path] = []
    env_sdk = os.environ.get("WXSHARE_MACOS_SDK", "").strip()
    if env_sdk:
        candidates.append(Path(env_sdk).expanduser())

    try:
        xc_proc = runner(
            ["/usr/bin/xcrun", "--show-sdk-path"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if getattr(xc_proc, "returncode", 1) == 0:
            xc_path = (getattr(xc_proc, "stdout", "") or "").strip()
            if xc_path:
                candidates.append(Path(xc_path))
    except Exception:
        pass

    for clt_sdk in (
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX15.5.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX15.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX14.sdk"),
    ):
        if clt_sdk not in candidates:
            candidates.append(clt_sdk)

    existing = [p for p in candidates if p.is_dir()]
    if not existing:
        raise InstallerError(
            "No macOS SDK found. Install Xcode Command Line Tools via `xcode-select --install`."
        )

    native_arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    for sdk in existing:
        try:
            probe = runner(
                [
                    swiftc_bin,
                    "-sdk",
                    str(sdk),
                    "-target",
                    f"{native_arch}-apple-macosx13.0",
                    "-typecheck",
                    "-",
                ],
                input="import AppKit\n",
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if getattr(probe, "returncode", 1) == 0:
                return sdk
        except Exception:
            continue

    return existing[0]


def render_host_info_plist_bytes(
    *,
    host_bundle_id: str,
    wxshare_cli_path: str,
    version: str = __version__,
) -> bytes:
    payload: dict[str, Any] = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "OrcaWeChatShare",
        "CFBundleExecutable": "OrcaWeChatShare",
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": host_bundle_id,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "OrcaWeChatShare",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleSupportedPlatforms": ["MacOSX"],
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "WXShareCLIPath": wxshare_cli_path,
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeName": "Shared Payload",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "None",
                "LSItemContentTypes": [
                    "public.zip-archive",
                    "com.pkware.zip-archive",
                    "public.item",
                    "public.data",
                    "public.content",
                ],
            }
        ],
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)


def render_extension_info_plist_bytes(
    *,
    extension_bundle_id: str,
    host_bundle_id: str,
    host_app_path: str,
    display_name: str,
    version: str = __version__,
) -> bytes:
    payload: dict[str, Any] = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": display_name,
        "CFBundleExecutable": DEFAULT_EXTENSION_NAME,
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": extension_bundle_id,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": display_name,
        "CFBundlePackageType": "XPC!",
        "CFBundleShortVersionString": version,
        "CFBundleSupportedPlatforms": ["MacOSX"],
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "13.0",
        "WXShareHostBundleIdentifier": host_bundle_id,
        "WXShareHostAppPath": host_app_path,
        "NSExtension": {
            "NSExtensionAttributes": {
                "NSExtensionActivationRule": SHARE_ACTIVATION_RULE,
            },
            "NSExtensionPointIdentifier": "com.apple.share-services",
            "NSExtensionPrincipalClass": "ShareViewController",
        },
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)


def _escape_strings_value(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _compile_universal(
    *,
    out_bin: Path,
    sdk_path: Path,
    swiftc_bin: str,
    extra_args: list[str],
    runner: Any,
) -> list[str]:
    built: list[tuple[str, Path]] = []
    errors: list[str] = []
    for arch in ("arm64", "x86_64"):
        arch_out = out_bin.with_name(f"{out_bin.name}.{arch}")
        cmd = [
            swiftc_bin,
            "-sdk",
            str(sdk_path),
            "-target",
            f"{arch}-apple-macosx13.0",
            "-swift-version",
            "5",
            "-O",
            *extra_args,
            "-o",
            str(arch_out),
        ]
        proc = runner(cmd, capture_output=True, text=True, check=False, timeout=120)
        if getattr(proc, "returncode", 1) == 0 and arch_out.is_file():
            built.append((arch, arch_out))
        else:
            errors.append(f"{arch}: {(getattr(proc, 'stderr', '') or '').strip()}")

    if not built:
        detail = "\n".join(errors)
        raise InstallerError(f"Failed to compile {out_bin.name}:\n{detail}")

    if len(built) == 2:
        lipo_proc = runner(
            ["/usr/bin/lipo", "-create", str(built[0][1]), str(built[1][1]), "-output", str(out_bin)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        for _, p in built:
            p.unlink(missing_ok=True)
        if getattr(lipo_proc, "returncode", 1) != 0:
            raise InstallerError(
                f"lipo failed for {out_bin.name}: {(getattr(lipo_proc, 'stderr', '') or '').strip()}"
            )
    else:
        built[0][1].replace(out_bin)

    return [arch for arch, _ in built]


def _run_checked(cmd: list[str], *, step: str, runner: Any, timeout: int = 60) -> None:
    proc = runner(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    if getattr(proc, "returncode", 1) != 0:
        detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        raise InstallerError(f"{step} failed (exit {proc.returncode}): {detail}")


def build_and_install_app(
    *,
    config: WxshareConfig | None = None,
    dest: Path | str | None = None,
    register: bool = True,
    display_name: str | None = None,
    bundle_id_prefix: str | None = None,
    sign_identity: str | None = None,
    force: bool = False,
    home: Path | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Compile, ad-hoc (or identity) codesign, install `OrcaWeChatShare.app`, and optionally register `SendToOrca.appex`."""
    if sys.platform != "darwin":
        raise InstallerError("`wxshare install` requires macOS (`darwin`).")

    cfg = config if config is not None else load_config(home=home)
    eff_prefix = validate_bundle_id_prefix(bundle_id_prefix or cfg.bundle_id_prefix)
    host_bundle_id = f"{eff_prefix}.host"
    extension_bundle_id = f"{host_bundle_id}.{DEFAULT_EXTENSION_NAME}"
    eff_display_name = (display_name or cfg.extension_display_name).strip()
    if not eff_display_name:
        raise InstallerError("Extension display name must be non-empty.")

    eff_sign_id = (sign_identity or cfg.codesign_identity or "-").strip()
    dest_app = normalize_dest_app_path(dest if dest is not None else cfg.app_install_path)

    if dest_app.is_symlink():
        raise InstallerSafetyError(f"Refusing to install over symlink path: {dest_app}")

    if dest_app.exists() and not force:
        existing_bid = read_app_bundle_id(dest_app)
        if existing_bid is not None and existing_bid != host_bundle_id:
            raise InstallerSafetyError(
                f"Refusing to overwrite {dest_app}: existing bundle ID is {existing_bid!r} "
                f"(expected {host_bundle_id!r}). Pass --force only if intentional."
            )

    swiftc_bin = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not Path(swiftc_bin).is_file():
        raise InstallerError(
            "Swift compiler (`swiftc`) not found. Run `xcode-select --install` first."
        )

    macos_src = locate_macos_sources()
    sdk_path = resolve_macos_sdk(swiftc_bin=swiftc_bin, runner=runner)
    wxshare_cli = resolve_wxshare_cli_path(home=home)

    with tempfile.TemporaryDirectory(prefix="wxshare-build-") as build_tmp:
        build_dir = Path(build_tmp)
        staged_app = build_dir / "OrcaWeChatShare.app"
        appex_dir = staged_app / "Contents" / "PlugIns" / f"{DEFAULT_EXTENSION_NAME}.appex"

        (staged_app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
        (staged_app / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
        (appex_dir / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
        for lproj in ("en.lproj", "zh-Hans.lproj"):
            (appex_dir / "Contents" / "Resources" / lproj).mkdir(parents=True, exist_ok=True)

        # 1. Generate .icns icons
        icon_gen_bin = build_dir / "icon_gen"
        _run_checked(
            [
                swiftc_bin,
                "-sdk",
                str(sdk_path),
                "-swift-version",
                "5",
                "-O",
                str(macos_src / "IconGen" / "generate_icons.swift"),
                "-framework",
                "AppKit",
                "-o",
                str(icon_gen_bin),
            ],
            step="Icon generator compile",
            runner=runner,
            timeout=60,
        )
        _run_checked(
            [str(icon_gen_bin), str(build_dir)],
            step="Bundle icon generation",
            runner=runner,
            timeout=60,
        )
        shutil.copy2(build_dir / "HostIcon.icns", staged_app / "Contents" / "Resources" / "AppIcon.icns")
        shutil.copy2(build_dir / "ExtIcon.icns", appex_dir / "Contents" / "Resources" / "AppIcon.icns")

        # 2. Compile HostApp and single generic SendToOrca.appex
        host_archs = _compile_universal(
            out_bin=staged_app / "Contents" / "MacOS" / "OrcaWeChatShare",
            sdk_path=sdk_path,
            swiftc_bin=swiftc_bin,
            extra_args=[
                str(macos_src / "HostApp" / "main.swift"),
                "-framework",
                "AppKit",
                "-framework",
                "Foundation",
            ],
            runner=runner,
        )
        ext_archs = _compile_universal(
            out_bin=appex_dir / "Contents" / "MacOS" / DEFAULT_EXTENSION_NAME,
            sdk_path=sdk_path,
            swiftc_bin=swiftc_bin,
            extra_args=[
                "-parse-as-library",
                "-application-extension",
                "-Xlinker",
                "-e",
                "-Xlinker",
                "_NSExtensionMain",
                str(macos_src / "ShareExtension" / "ShareViewController.swift"),
                "-framework",
                "AppKit",
                "-framework",
                "Foundation",
                "-framework",
                "UniformTypeIdentifiers",
            ],
            runner=runner,
        )

        # 3. Write Info.plist, PkgInfo, and InfoPlist.strings
        host_plist_path = staged_app / "Contents" / "Info.plist"
        host_plist_path.write_bytes(
            render_host_info_plist_bytes(
                host_bundle_id=host_bundle_id,
                wxshare_cli_path=wxshare_cli,
            )
        )
        (staged_app / "Contents" / "PkgInfo").write_bytes(b"APPL????")

        ext_plist_path = appex_dir / "Contents" / "Info.plist"
        ext_plist_path.write_bytes(
            render_extension_info_plist_bytes(
                extension_bundle_id=extension_bundle_id,
                host_bundle_id=host_bundle_id,
                host_app_path=str(dest_app),
                display_name=eff_display_name,
            )
        )

        esc_disp = _escape_strings_value(eff_display_name)
        strings_content = (
            f'"CFBundleDisplayName" = "{esc_disp}";\n'
            f'"CFBundleName" = "{esc_disp}";\n'
        )
        for lproj in ("en.lproj", "zh-Hans.lproj"):
            (appex_dir / "Contents" / "Resources" / lproj / "InfoPlist.strings").write_text(
                strings_content, encoding="utf-8"
            )

        _run_checked(
            ["/usr/bin/plutil", "-lint", str(host_plist_path), str(ext_plist_path)],
            step="plutil lint",
            runner=runner,
        )
        runner(["/usr/bin/xattr", "-cr", str(staged_app)], capture_output=True, text=True, check=False)

        # 4. Codesign inside-out (.appex with sandbox entitlements -> outer .app)
        entitlements_path = macos_src / "ShareExtension" / "ShareExtension.entitlements"
        _run_checked(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                eff_sign_id,
                "--entitlements",
                str(entitlements_path),
                str(appex_dir),
            ],
            step="Codesign SendToOrca.appex",
            runner=runner,
        )
        _run_checked(
            ["/usr/bin/codesign", "--force", "--sign", eff_sign_id, str(staged_app)],
            step="Codesign OrcaWeChatShare.app",
            runner=runner,
        )
        _run_checked(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(staged_app)],
            step="Verify staged codesign",
            runner=runner,
        )

        # 5. Copy to destination
        if register and dest_app == cfg.app_install_path:
            runner(["/usr/bin/pkill", "-x", DEFAULT_EXTENSION_NAME], capture_output=True, text=True, check=False)

        dest_app.parent.mkdir(parents=True, exist_ok=True)
        if dest_app.exists():
            shutil.rmtree(dest_app)
        _run_checked(
            ["/usr/bin/ditto", str(staged_app), str(dest_app)],
            step=f"Install bundle to {dest_app}",
            runner=runner,
        )
        runner(["/usr/bin/xattr", "-cr", str(dest_app)], capture_output=True, text=True, check=False)
        _run_checked(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(dest_app)],
            step="Verify installed codesign",
            runner=runner,
        )

    installed_appex = dest_app / "Contents" / "PlugIns" / f"{DEFAULT_EXTENSION_NAME}.appex"
    registered = False
    if register:
        if LSREGISTER_PATH.is_file() and os.access(LSREGISTER_PATH, os.X_OK):
            runner(
                [str(LSREGISTER_PATH), "-f", "-R", "-trusted", str(dest_app)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        _run_checked(
            ["/usr/bin/pluginkit", "-a", str(installed_appex)],
            step="pluginkit register",
            runner=runner,
        )
        _run_checked(
            ["/usr/bin/pluginkit", "-e", "use", "-i", extension_bundle_id],
            step="pluginkit enable",
            runner=runner,
        )
        registered = True

    return {
        "ok": True,
        "dest_app": str(dest_app),
        "appex_path": str(installed_appex),
        "host_bundle_id": host_bundle_id,
        "extension_bundle_id": extension_bundle_id,
        "display_name": eff_display_name,
        "sign_identity": eff_sign_id,
        "sdk_path": str(sdk_path),
        "architectures": sorted(set(host_archs) & set(ext_archs)) or host_archs,
        "registered": registered,
    }


def uninstall_app(
    *,
    config: WxshareConfig | None = None,
    app_path: Path | str | None = None,
    purge_data: bool = False,
    dry_run: bool = False,
    home: Path | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Safely unregister `SendToOrca.appex`, delete matching `OrcaWeChatShare.app`, and optionally purge config/state."""
    cfg = config if config is not None else load_config(home=home)
    target_app = normalize_dest_app_path(app_path if app_path is not None else cfg.app_install_path)

    if target_app.is_symlink():
        raise InstallerSafetyError(f"Refusing to uninstall symlinked app path: {target_app}")

    removed_paths: list[str] = []
    preserved_external_inbox: str | None = None
    unregistered = False
    app_found = target_app.exists()

    if app_found:
        if not target_app.is_dir():
            raise InstallerSafetyError(f"Target app path is not a directory bundle: {target_app}")
        actual_bid = read_app_bundle_id(target_app)
        if actual_bid != cfg.host_bundle_id:
            raise InstallerSafetyError(
                f"Refusing to remove {target_app}: bundle ID is {actual_bid!r} "
                f"(expected {cfg.host_bundle_id!r})."
            )

        appex_path = target_app / "Contents" / "PlugIns" / f"{DEFAULT_EXTENSION_NAME}.appex"
        if not dry_run:
            if appex_path.exists() and Path("/usr/bin/pluginkit").is_file():
                pk_proc = runner(
                    ["/usr/bin/pluginkit", "-r", str(appex_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )
                unregistered = getattr(pk_proc, "returncode", 1) == 0
            shutil.rmtree(target_app)
        removed_paths.append(str(target_app))

    if purge_data:
        state_resolved = cfg.state_dir.expanduser().resolve(strict=False)
        inbox_resolved = cfg.inbox_dir.expanduser().resolve(strict=False)
        inbox_inside_state = inbox_resolved == state_resolved or state_resolved in inbox_resolved.parents

        for dir_to_purge in (cfg.config_dir.expanduser(), cfg.state_dir.expanduser()):
            if dir_to_purge.is_symlink():
                raise InstallerSafetyError(f"Refusing to purge symlinked directory: {dir_to_purge}")
            if dir_to_purge.exists():
                if not dry_run:
                    shutil.rmtree(dir_to_purge)
                removed_paths.append(str(dir_to_purge))

        if not inbox_inside_state and cfg.inbox_dir.expanduser().exists():
            # Protect shared external inbox directories (e.g., ~/.local/share/wxclaw/inbox)
            preserved_external_inbox = str(cfg.inbox_dir.expanduser())

    return {
        "ok": True,
        "dry_run": dry_run,
        "app_path": str(target_app),
        "app_found": app_found,
        "expected_bundle_id": cfg.host_bundle_id,
        "unregistered": unregistered,
        "purge_data": purge_data,
        "removed_paths": removed_paths,
        "preserved_external_inbox": preserved_external_inbox,
        "cli_uninstall_hint": "uv tool uninstall wxshare",
    }
