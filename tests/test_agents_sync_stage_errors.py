"""agents sync 失败必须点名阶段与原因，RESULT 不能只写 agents sync failed。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parent.parent
SYNC_SH = ROOT / "scripts" / "modules" / "agents" / "sync.sh"
SYNC_ALL = ROOT / "src" / "agents" / "sync_all.py"
CONFIG_SH = ROOT / "scripts" / "modules" / "agents" / "config.sh"


def _stub_agents(
    root: Path,
    *,
    instructions_rc: int = 0,
    bridge_rc: int = 0,
    openspec_rc: int = 0,
) -> None:
    agents = root / "src" / "agents"
    agents.mkdir(parents=True)
    (agents / "instructions.py").write_text(
        dedent(
            f"""\
            import sys
            print("stub instructions")
            if {instructions_rc}:
                sys.stderr.write("error: instructions failed\\n")
            raise SystemExit({instructions_rc})
            """
        ),
        encoding="utf-8",
    )
    (agents / "antigravity_bridge.py").write_text(
        dedent(
            f"""\
            import sys
            print("stub bridge")
            if {bridge_rc}:
                sys.stderr.write("error: antigravity bridge: invalid skills.json\\n")
            raise SystemExit({bridge_rc})
            """
        ),
        encoding="utf-8",
    )
    (agents / "openspec_skills.py").write_text(
        f'print("stub openspec")\nraise SystemExit({openspec_rc})\n',
        encoding="utf-8",
    )


def _run_sync_all(root: Path, home: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["DOTFILES_ROOT"] = str(root)
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    return subprocess.run(
        [sys.executable, str(SYNC_ALL), "--root", str(root)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        check=False,
    )


def test_sync_sh_delegates_to_sync_all() -> None:
    text = SYNC_SH.read_text(encoding="utf-8")
    assert "src/agents/sync_all.py" in text


def test_sync_sh_names_failed_instructions_stage(tmp_path: Path) -> None:
    root = tmp_path / "root"
    home = tmp_path / "home"
    home.mkdir()
    _stub_agents(root, instructions_rc=1)
    result = _run_sync_all(root, home)
    combined = result.stdout + result.stderr
    assert result.returncode == 1
    assert "有阶段失败: instructions" in combined
    assert "有阶段失败: bridge" not in combined
    assert "有阶段失败: openspec" not in combined


def test_sync_sh_names_every_failed_stage(tmp_path: Path) -> None:
    root = tmp_path / "root"
    home = tmp_path / "home"
    home.mkdir()
    _stub_agents(root, instructions_rc=1, openspec_rc=2)
    result = _run_sync_all(root, home)
    combined = result.stdout + result.stderr
    assert result.returncode == 2
    assert "有阶段失败: instructions, openspec" in combined


def test_sync_sh_forwards_stage_error_line_to_summary(tmp_path: Path) -> None:
    """阶段失败时汇总必须带上子进程自己的 error 行，否则原因滚出窗口就丢了。"""
    root = tmp_path / "root"
    home = tmp_path / "home"
    home.mkdir()
    _stub_agents(root, bridge_rc=1)
    result = _run_sync_all(root, home)
    assert result.returncode == 1
    assert "有阶段失败: bridge" in result.stderr
    assert "antigravity bridge: invalid skills.json" in result.stderr


def test_config_sh_forwards_named_stage_to_result() -> None:
    text = CONFIG_SH.read_text(encoding="utf-8")
    assert 'dotf_result_failed "agents sync failed"' not in text
    assert "grep '^error: agents sync 有阶段失败'" in text
    assert 'dotf_result_failed "${reason:-agents sync failed}"' in text
