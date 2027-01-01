"""校验 SDK 版本单一真相源、core-dev profile 展开及单机 Pull 追平函数。"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_versions_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("\"'")
    return out


def test_sdk_versions_sh_is_valid_and_referenced_by_lib_sh() -> None:
    versions_file = REPO_ROOT / "scripts" / "modules" / "sdk" / "versions.sh"
    lib_sh = REPO_ROOT / "scripts" / "modules" / "sdk" / "lib.sh"

    assert versions_file.is_file()
    versions = _parse_versions_env(versions_file)
    for key in ("GO_VERSION", "PYTHON_VERSION", "NODE_VERSION"):
        assert key in versions
        assert re.fullmatch(r"\d+\.\d+\.\d+", versions[key]), f"invalid semver for {key}: {versions[key]}"

    lib_text = lib_sh.read_text(encoding="utf-8")
    assert "scripts/modules/sdk/versions.sh" in lib_text
    assert 'source "$versions_file"' in lib_text


def test_profiles_include_core_dev_baseline() -> None:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "src"))
    from dotf_core import planner, registry  # noqa: PLC0415

    profs = registry.load_profiles(REPO_ROOT / "profiles.yaml")
    profiles_map = profs["profiles"]
    assert "core-dev" in profiles_map

    for profile_name in ("remote", "desktop"):
        expanded_list, _ = planner.expand_profile_modules(profile_name, profiles_map)
        expanded = set(expanded_list)
        for required in ("senv", "grepom", "agents"):
            assert required in expanded, f"{profile_name} profile missing {required}"


def test_post_zsh_defines_dev_sync_local_and_senv_unlock() -> None:
    post_zsh = REPO_ROOT / "config" / "shell" / "zsh" / "modules" / "post.zsh"
    text = post_zsh.read_text(encoding="utf-8")
    assert "dev-sync-local()" in text
    assert "senv-unlock()" in text
    assert "senv session status" in text
    assert "senv skill apply --default --yes" in text
    # 确保无 zsh 语法错误（若本机有 zsh）
    res = subprocess.run(["zsh", "-n", str(post_zsh)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
