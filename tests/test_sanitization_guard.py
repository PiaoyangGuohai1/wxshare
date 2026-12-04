"""Unit tests for `scripts/check_sanitized.py` repository leak guard."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_sanitized.py"


def _load_checker_module():
    spec = importlib.util.spec_from_file_location("check_sanitized", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_repository_itself_passes_sanitization_guard() -> None:
    mod = _load_checker_module()
    skill_path = (REPO_ROOT / "skills" / "wxshare" / "SKILL.md").resolve()
    assert skill_path.is_file()
    skill_lines = skill_path.read_text(encoding="utf-8").splitlines()
    assert 10 <= len(skill_lines) <= 80
    assert skill_lines[0] == "---"
    assert any(line.strip() == "name: wxshare" for line in skill_lines[:10])
    assert skill_path in [p.resolve() for p in mod.iter_repo_files(REPO_ROOT)]

    scanned_count, violations = mod.scan_repository(REPO_ROOT)
    assert scanned_count >= 19
    assert violations == []
    assert mod.main(["--root", str(REPO_ROOT)]) == 0


def test_sanitization_guard_catches_user_paths_private_keys_mirrors_and_custom_patterns(
    tmp_path: Path,
) -> None:
    mod = _load_checker_module()

    clean_file = tmp_path / "clean.md"
    clean_file.write_text("Example doc path: /Users/alice/Workspace/demo\n", encoding="utf-8")
    _, clean_violations = mod.scan_repository(tmp_path)
    assert clean_violations == []

    leaked_file = tmp_path / "leaked.py"
    pem_hdr = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    sample_home = "/Users/" + "realperson_xyz/secret"
    leaked_file.write_text(
        f'REAL_HOME = "{sample_home}"\nKEY = "{pem_hdr}"\nORG = "InternalCorpTag"\n',
        encoding="utf-8",
    )

    bad_pyproject = tmp_path / "pyproject.toml"
    bad_pyproject.write_text('[[tool.uv.index]]\nurl = "https://example.com"\n', encoding="utf-8")

    _, violations = mod.scan_repository(tmp_path, extra_patterns=("internalcorptag",))
    assert len(violations) == 4
    joined = "\n".join(violations)
    assert "hardcoded user path" in joined
    assert "PEM private key header" in joined
    assert "hardcoded mirror index in pyproject.toml" in joined
    assert "forbidden custom pattern" in joined
    assert mod.main(["--root", str(tmp_path), "--pattern", "InternalCorpTag"]) == 1
