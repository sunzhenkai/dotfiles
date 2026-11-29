"""Tests for scripts/modules/sdk/lib.sh node migration guard and sdk/doctor.sh."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _make_exec(path: Path, content: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def _setup_fake_sdk_env(
    tmp_home: Path,
    *,
    current_node: str = "24.14.0",
    current_go: str = "1.24.9",
    current_python: str = "3.13.12",
    npm_ls_payload: dict | None = None,
    fail_install_pkg: str = "",
) -> tuple[dict[str, str], Path]:
    tools_dir = tmp_home / "tools"
    mise_data = tmp_home / ".local" / "share" / "mise"
    shims_dir = mise_data / "shims"
    tools_dir.mkdir(parents=True, exist_ok=True)
    shims_dir.mkdir(parents=True, exist_ok=True)
    log_file = tmp_home / "mise.log"
    payload_json = json.dumps(npm_ls_payload or {"dependencies": {}})

    mise_script = f"""#!/usr/bin/env bash
set -euo pipefail
LOG="{log_file}"
printf '%s\\n' "$*" >> "$LOG"
cmd="${{1:-}}"
case "$cmd" in
  current)
    case "${{2:-}}" in
      node) printf '%s\\n' "{current_node}" ;;
      go) printf '%s\\n' "{current_go}" ;;
      python) printf '%s\\n' "{current_python}" ;;
    esac
    exit 0
    ;;
  install|use|reshim|ls)
    exit 0
    ;;
  activate)
    printf 'true\\n'
    exit 0
    ;;
  exec)
    spec="${{2:-}}"
    shift 2
    if [ "${{1:-}}" = "--" ]; then shift; fi
    if [ "${{1:-}}" = "npm" ] && [ "${{2:-}}" = "ls" ]; then
      printf '%s\\n' '{payload_json}'
      exit 0
    fi
    if [ "${{1:-}}" = "npm" ] && [ "${{2:-}}" = "install" ] && [ "${{3:-}}" = "-g" ]; then
      pkg="${{4:-}}"
      if [ -n "{fail_install_pkg}" ] && [[ "$pkg" == *"{fail_install_pkg}"* ]]; then
        echo "mock npm install failed for $pkg" >&2
        exit 1
      fi
      exit 0
    fi
    exit 0
    ;;
esac
exit 0
"""
    _make_exec(tools_dir / "mise", mise_script)

    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    env["MISE_DATA_DIR"] = str(mise_data)
    env["XDG_DATA_HOME"] = str(tmp_home / ".local" / "share")
    env["PATH"] = f"{shims_dir}:{tools_dir}:/usr/bin:/bin"
    return env, log_file


def _run_setup_sdk(env: dict[str, str], target_node: str = "24.22.1") -> subprocess.CompletedProcess[str]:
    run_env = env.copy()
    run_env["DOTF_SDK_NODE_VERSION"] = target_node
    return subprocess.run(
        [
            "bash",
            "-c",
            f'export SCRIPT_DIR="{ROOT}"; source "{ROOT}/scripts/modules/sdk/lib.sh"; setup_sdk',
        ],
        capture_output=True,
        text=True,
        env=run_env,
        cwd=str(ROOT),
        check=False,
    )


def test_setup_sdk_migrates_third_party_globals_before_switch(tmp_home: Path) -> None:
    payload = {
        "dependencies": {
            "npm": {"version": "11.0.0"},
            "corepack": {"version": "0.31.0"},
            "semver": {"version": "7.6.3"},
            "nopt": {"version": "7.2.1"},
            "node-gyp": {"version": "10.2.0"},
            "@earendil-works/pi-coding-agent": {"version": "1.7.0"},
            "@openai/codex": {"version": "0.172.0"},
        }
    }
    env, log_file = _setup_fake_sdk_env(tmp_home, current_node="24.14.0", npm_ls_payload=payload)
    r = _run_setup_sdk(env, target_node="24.22.1")
    assert r.returncode == 0, r.stderr + r.stdout

    lines = log_file.read_text(encoding="utf-8").splitlines()
    install_lines = [ln for ln in lines if "exec node@24.22.1 -- npm install -g " in ln]
    assert install_lines == [
        "exec node@24.22.1 -- npm install -g @earendil-works/pi-coding-agent@1.7.0",
        "exec node@24.22.1 -- npm install -g @openai/codex@0.172.0",
    ]
    assert "use -g node@24.22.1" in lines
    assert lines.index("use -g node@24.22.1") > lines.index(install_lines[-1])


def test_setup_sdk_refuses_switch_when_migration_fails(tmp_home: Path) -> None:
    payload = {
        "dependencies": {
            "@earendil-works/pi-coding-agent": {"version": "1.7.0"},
            "@openai/codex": {"version": "0.172.0"},
        }
    }
    env, log_file = _setup_fake_sdk_env(
        tmp_home,
        current_node="24.14.0",
        npm_ls_payload=payload,
        fail_install_pkg="@openai/codex",
    )
    r = _run_setup_sdk(env, target_node="24.22.1")
    assert r.returncode != 0
    assert "refusing to switch node" in r.stderr
    assert "mise exec node@24.22.1 -- npm install -g @openai/codex@0.172.0 && mise use -g node@24.22.1" in r.stderr

    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert "use -g node@24.22.1" not in lines


def test_setup_sdk_skips_use_when_already_at_target_version(tmp_home: Path) -> None:
    env, log_file = _setup_fake_sdk_env(
        tmp_home,
        current_node="24.22.1",
        current_go="1.24.9",
        current_python="3.13.12",
    )
    r = _run_setup_sdk(env, target_node="24.22.1")
    assert r.returncode == 0, r.stderr + r.stdout

    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert not any(ln.startswith("use -g ") for ln in lines)


def test_setup_sdk_switches_directly_when_only_builtin_pkgs(tmp_home: Path) -> None:
    payload = {
        "dependencies": {
            "npm": {"version": "11.0.0"},
            "corepack": {"version": "0.31.0"},
            "semver": {"version": "7.6.3"},
            "nopt": {"version": "7.2.1"},
            "node-gyp": {"version": "10.2.0"},
        }
    }
    env, log_file = _setup_fake_sdk_env(tmp_home, current_node="24.14.0", npm_ls_payload=payload)
    r = _run_setup_sdk(env, target_node="24.22.1")
    assert r.returncode == 0, r.stderr + r.stdout

    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert not any("npm install -g" in ln for ln in lines)
    assert "use -g node@24.22.1" in lines


def test_sdk_doctor_l1_detects_stale_and_valid_mise_shims(tmp_home: Path) -> None:
    mise_data = tmp_home / ".local" / "share" / "mise"
    shims_dir = mise_data / "shims"
    tools_dir = tmp_home / "tools"
    _make_exec(shims_dir / "pi")
    _make_exec(shims_dir / "codex")
    real_pi = _make_exec(mise_data / "installs" / "node" / "24.22.1" / "bin" / "pi")

    mise_script = f"""#!/bin/sh
if [ "$1" = "which" ] && [ "$2" = "pi" ]; then
  printf '%s\\n' "{real_pi}"
  exit 0
fi
exit 1
"""
    _make_exec(tools_dir / "mise", mise_script)

    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    env["MISE_DATA_DIR"] = str(mise_data)
    env["PATH"] = f"{shims_dir}:{tools_dir}:/usr/bin:/bin"

    r_fail = subprocess.run(
        ["bash", str(ROOT / "scripts" / "lib" / "dispatch_doctor.sh"), "sdk", "--deep"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        check=False,
    )
    assert r_fail.returncode != 0
    assert f"pass  sdk-node: 'pi' 可解析 ({real_pi})" in r_fail.stdout
    assert "fail  sdk-node: 'codex' 命中失效 mise shim" in r_fail.stdout
    assert "RESULT\tfailed" in r_fail.stdout
