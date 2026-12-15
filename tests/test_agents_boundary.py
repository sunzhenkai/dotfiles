"""P2 agents 边界：聚合 install 展开、单工具不隐式 sync。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import isolate_agents_sync_for_test

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src" / "agents"))
from common import TOOLS  # noqa: E402


def test_agents_install_plan_expands_tools() -> None:
    r = subprocess.run(
        [
            "python3",
            str(ROOT / "src" / "dotf_core" / "planner.py"),
            "plan",
            "--actions",
            "install",
            "--modules",
            "agents",
            "--os",
            "ubuntu",
            "--format",
            "machine",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    document = json.loads(r.stdout)
    assert document["header"] == "DOTF_EXECUTION_PLAN"
    planned = {(action["action"], action["module"]) for action in document["actions"]}
    for tool in ("grok", "opencode", "codex", "kimi-code", "pi", "omp", "zcode", "claude-code", "claude-plugins", "antigravity"):
        assert ("install", tool) in planned
    # 已移除的 vendor 不进安装计划
    assert ("install", "claude") not in planned
    assert ("install", "qoder") not in planned
    assert ("install", "codebuddy-code") not in planned
    assert ("install", "mcode") not in planned


def test_removed_vendors_not_in_tools_or_bundle() -> None:
    for removed in ("claude", "qoder", "codebuddy-code", "mcode"):
        assert removed not in TOOLS
    assert "grok" in TOOLS
    assert "zcode" in TOOLS
    assert "antigravity" in TOOLS
    assert "kiro" not in TOOLS
    bundle = (ROOT / "src" / "dotf_core" / "planner.py").read_text(encoding="utf-8")
    assert (
        'AGENTS_INSTALL_BUNDLE = ("grok", "opencode", "codex", "kimi-code", "pi", "omp", "zcode", "claude-code", "claude-plugins", "antigravity")'
        in bundle
    )


def test_agents_config_plan_does_not_pull_tool_configs() -> None:
    r = subprocess.run(
        [
            "python3",
            str(ROOT / "src" / "dotf_core" / "planner.py"),
            "plan",
            "--actions",
            "config",
            "--modules",
            "agents",
            "--os",
            "ubuntu",
            "--format",
            "machine",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )
    assert r.returncode == 0, r.stdout
    planned = {(action["action"], action["module"]) for action in json.loads(r.stdout)["actions"]}
    assert ("config", "agents") in planned
    assert ("config", "claude") not in planned
    assert ("config", "grok") not in planned


def test_grok_install_plan_is_solo() -> None:
    for requested in ("grok", "cursor"):
        r = subprocess.run(
            [
                "python3",
                str(ROOT / "src" / "dotf_core" / "planner.py"),
                "plan",
                "--actions",
                "install",
                "--modules",
                requested,
                "--os",
                "ubuntu",
                "--format",
                "machine",
            ],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            check=False,
        )
        assert r.returncode == 0, r.stdout
        planned = {(action["action"], action["module"]) for action in json.loads(r.stdout)["actions"]}
        assert ("install", "grok") in planned
        assert ("install", "kiro") not in planned
        assert ("install", "agents") not in planned


def test_single_tool_config_source_has_no_sync_call() -> None:
    text = (ROOT / "scripts" / "lib" / "dispatch_config.sh").read_text(encoding="utf-8")
    # install_grok / install_cursor 等函数体内不应再调用 sync
    assert "sync_agents grok" not in text
    assert "sync_agents cursor" not in text
    assert "sync_agents kiro" not in text
    assert "sync_agents codex" not in text
    assert "sync_agents opencode" not in text
    assert "sync_agents kimi-code" not in text
    assert "sync_agents pi" not in text
    assert "sync_agents zcode" not in text
    # 聚合入口仍保留
    assert "sync_agents all" in text or "sync_agents()" in text


def test_sync_dry_run_idempotent(tmp_home: Path) -> None:
    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    cmd = [
        "bash",
        str(ROOT / "scripts" / "modules" / "agents" / "sync.sh"),
        "--dry-run",
    ]
    r1 = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(ROOT))
    r2 = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(ROOT))
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    assert "agents sync" in r1.stdout
    assert r1.stdout == r2.stdout


def test_skills_sync_targets_shared_agents_dir(tmp_home: Path) -> None:
    """skills 同步与 tool 无关：写共享目录、Kiro 例外镜像与 shims。"""
    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    r = subprocess.run(
        [
            "bash",
            str(ROOT / "scripts" / "modules" / "agents" / "sync.sh"),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    assert r.returncode == 0, r.stderr + r.stdout
    written = [line[4:] for line in r.stdout.splitlines() if line.startswith("  + ")]
    assert written, r.stdout
    allowed = (
        tmp_home / ".agents" / "skills",
        tmp_home / ".agents" / "AGENTS.md",
        tmp_home / ".local" / "bin",
        tmp_home / ".claude" / "skills",
        tmp_home / ".claude" / "CLAUDE.md",
        tmp_home / ".codex" / "AGENTS.md",
        tmp_home / ".cursor" / "rules",
        tmp_home / ".pi" / "agent" / "AGENTS.md",
        tmp_home / ".qoder" / "AGENTS.md",
        tmp_home / ".gemini" / "GEMINI.md",
    )
    for dest in written:
        assert any(dest.startswith(str(prefix)) for prefix in allowed), dest


def test_dotf_agents_config_executes_skills_sync(tmp_home: Path) -> None:
    isolate_agents_sync_for_test(tmp_home)
    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    env["XDG_STATE_HOME"] = str(tmp_home / ".local" / "state")
    r = subprocess.run(
        [
            "bash",
            str(ROOT / "bin" / "dotf"),
            "agents",
            "-c",
            "--yes",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        check=False,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert "--- instructions ---" in r.stdout
    assert "--- skills ---" in r.stdout
    assert "planning…" in r.stdout
    assert "--- openspec skills ---" in r.stdout
    assert (tmp_home / ".agents" / "AGENTS.md").is_file()
    assert (tmp_home / ".agents" / "skills" / "taskrail" / "SKILL.md").is_file()
    assert (tmp_home / ".claude" / "skills" / "taskrail" / "SKILL.md").is_file()
    assert not (tmp_home / ".kiro").exists()
