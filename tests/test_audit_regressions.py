"""Regression tests for security, data-loss, upgrade, registry, and executor fixes."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "agents"))

from agents import instructions, managed_runtime  # noqa: E402
from dotf_core import packages, registry as modules  # noqa: E402


def _copy_skill(skill_dir: Path, _skill_id: str) -> bytes:
    return (skill_dir / "SKILL.md").read_bytes()


def test_skills_plan_preserves_skill_dirs_on_concurrent_recompute(tmp_home: Path, tmp_path: Path) -> None:
    """Concurrent manifest update must recompute with original skill_dirs, not prune third-party skills."""
    repo = tmp_path / "repo"
    (repo / "agents" / "skills").mkdir(parents=True)
    (repo / "agents" / "runtime.yaml").write_bytes(
        (ROOT / "agents" / "runtime.yaml").read_bytes()
    )
    ext_skill = tmp_path / "third-party" / "ext-one"
    ext_skill.mkdir(parents=True)
    (ext_skill / "SKILL.md").write_text("# ext-one\n", encoding="utf-8")

    layout = tmp_home / ".agents" / "skills"
    state = tmp_home / ".local" / "state"
    plan = managed_runtime.compile_skills_plan(
        repo,
        _copy_skill,
        home=tmp_home,
        state_home=state,
        target_root=layout,
        owner_prefix="agents:skills",
        include_unlisted=True,
        only_ids=frozenset({"ext-one"}),
        skill_dirs={"ext-one": ext_skill},
    )
    assert plan.skill_dirs == (("ext-one", str(ext_skill)),)
    first = managed_runtime.apply_skills_plan(plan, _copy_skill)
    assert first.status == "changed"
    assert (layout / "ext-one" / "SKILL.md").is_file()

    # Compile a second plan before a concurrent manifest mutation occurs.
    second_plan = managed_runtime.compile_skills_plan(
        repo,
        _copy_skill,
        home=tmp_home,
        state_home=state,
        target_root=layout,
        owner_prefix="agents:skills",
        include_unlisted=True,
        only_ids=frozenset({"ext-one"}),
        skill_dirs={"ext-one": ext_skill},
    )
    other_skill = tmp_path / "third-party" / "ext-two"
    other_skill.mkdir(parents=True)
    (other_skill / "SKILL.md").write_text("# ext-two\n", encoding="utf-8")
    other_plan = managed_runtime.compile_skills_plan(
        repo,
        _copy_skill,
        home=tmp_home,
        state_home=state,
        target_root=tmp_home / ".claude" / "skills",
        owner_prefix="agents:claude-skills",
        include_unlisted=True,
        only_ids=frozenset({"ext-two"}),
        skill_dirs={"ext-two": other_skill},
    )
    managed_runtime.apply_skills_plan(other_plan, _copy_skill)

    # Apply stale second_plan -> triggers concurrent recompute; must keep ext-one instead of pruning it.
    reapplied = managed_runtime.apply_skills_plan(second_plan, _copy_skill)
    assert reapplied.pruned == 0
    assert (layout / "ext-one" / "SKILL.md").is_file()


def test_instructions_does_not_unlink_ancestor_directory_symlink(tmp_home: Path, tmp_path: Path) -> None:
    """When ~/.claude is a directory symlink, instructions sync must fail closed, never unlink ~/.claude."""
    real_claude = tmp_path / "real-claude"
    real_claude.mkdir()
    sentinel = real_claude / "settings.json"
    sentinel.write_text('{"keep": true}\n', encoding="utf-8")
    claude_link = tmp_home / ".claude"
    claude_link.symlink_to(real_claude)

    plan = instructions.compile_instructions_plan(
        ROOT,
        home=tmp_home,
        state_home=tmp_home / ".local" / "state",
        on_conflict="backup",
        on_takeover="backup",
    )
    claude_conflicts = [c for c in plan.conflicts if ".claude" in c.target]
    assert claude_conflicts, "expected unsafe conflict on symlinked ancestor ~/.claude"
    assert claude_link.is_symlink()
    assert claude_link.resolve() == real_claude.resolve()
    assert sentinel.is_file()


def test_codex_is_manual_upgrade_not_fake_version_probe() -> None:
    codex = packages.STANDALONE_BY_MODULE["codex"]
    assert codex.upgrade_kind == "manual"
    assert "--version" not in codex.upgrade_args

    status, upgradable, reason = packages._compare_probe_result(
        "2.0.0",
        "1.0.0",
        manual=(codex.upgrade_kind == "manual"),
    )
    assert status == "outdated"
    assert upgradable is False
    assert reason and ("手动" in reason or "manual" in reason.lower())


def test_safe_extract_zip_preserves_exec_bits_and_blocks_zip_slip(tmp_path: Path) -> None:
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        info = zipfile.ZipInfo("aws/dist/aws")
        info.external_attr = (stat.S_IFREG | 0o755) << 16
        zf.writestr(info, b"#!/bin/sh\necho ok\n")

    dest = tmp_path / "out"
    dest.mkdir()
    packages._safe_extract_zip(good_zip, dest)
    extracted = dest / "aws" / "dist" / "aws"
    assert extracted.is_file()
    assert stat.S_IMODE(extracted.stat().st_mode) & stat.S_IXUSR

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", b"pwned")
    with pytest.raises(ValueError, match="不安全"):
        packages._safe_extract_zip(bad_zip, dest)
    assert not (tmp_path / "escape.txt").exists()


def test_run_upgrades_respects_continue_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    def fake_standalone(item: packages.PackageItem) -> packages.UpgradeResult:
        called.append(item.name)
        if item.name == "first":
            return packages.UpgradeResult(item.name, "standalone", item.current, item.current, "failed", "boom")
        return packages.UpgradeResult(item.name, "standalone", item.current, item.latest, "upgraded", "ok")

    monkeypatch.setattr(packages, "_upgrade_standalone_item", fake_standalone)
    items = [
        packages.PackageItem("first", "standalone", "1.0", "2.0", "outdated", upgradable=True),
        packages.PackageItem("second", "standalone", "1.0", "2.0", "outdated", upgradable=True),
    ]
    report = packages.CheckReport(os_id="linux", backends=[], items=items)

    res_fail_fast = packages.run_upgrades(report, items, continue_on_error=False)
    assert called == ["first"]
    assert [r.status for r in res_fail_fast.results] == ["failed", "skipped"]

    called.clear()
    res_continue = packages.run_upgrades(report, items, continue_on_error=True)
    assert called == ["first", "second"]
    assert [r.status for r in res_continue.results] == ["failed", "upgraded"]


def test_registry_detects_target_overlap_and_orphan_handlers(tmp_path: Path) -> None:
    reg = [
        {
            "name": "mod-a",
            "kind": "config",
            "doctor": True,
            "config": {
                "source": "config/a",
                "target": "~/.config/shared",
                "strategy": "copy",
                "writable": True,
                "sensitive": False,
                "preserve": [],
                "exclude": [],
            },
        },
        {
            "name": "mod-b",
            "kind": "config",
            "doctor": True,
            "config": {
                "source": "config/b",
                "target": "~/.config/shared/sub",
                "strategy": "copy",
                "writable": True,
                "sensitive": False,
                "preserve": [],
                "exclude": [],
            },
        },
    ]
    hdir = tmp_path / "handlers"
    orphan = hdir / "retired-ghost"
    orphan.mkdir(parents=True)
    (orphan / "install.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")

    errors = modules.validate_registry(
        reg,
        profiles_data={"version": 1, "default": None, "profiles": {}},
        strict_handlers=True,
        handlers_dir=hdir,
        check_orphan_handlers=True,
    )
    assert any("目标重叠" in err for err in errors), errors
    assert any("孤儿处理器目录" in err and "retired-ghost" in err for err in errors), errors


def test_pure_doctor_plan_runs_without_tty_or_journal_and_checks_extra_configs(
    tmp_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handlers = tmp_path / "handlers"
    handlers.mkdir()
    reg_file = tmp_path / "modules.yaml"
    prof_file = tmp_path / "profiles.yaml"
    reg_file.write_text(
        """version: 1
modules:
  - name: demo
    kind: config
    doctor: true
    config:
      source: config/tools/git
      target: ~/.config/demo
      strategy: copy
      writable: true
      sensitive: false
      target_mode: "0755"
      preserve: []
      exclude: []
    extra_configs:
      - id: sidecar
        source: config/tools/git/config
        target: ~/.config/demo-sidecar
        strategy: copy
        writable: true
        sensitive: false
        target_mode: "0644"
        preserve: []
        exclude: []
""",
        encoding="utf-8",
    )
    prof_file.write_text("version: 1\ndefault: full\nprofiles:\n  full:\n    modules: [demo]\n", encoding="utf-8")

    (tmp_home / ".config" / "demo").mkdir(parents=True)
    # Deliberately leave ~/.config/demo-sidecar missing.
    monkeypatch.setenv("DOTF_REGISTRY_PATH", str(reg_file))
    monkeypatch.setenv("DOTF_PROFILES_PATH", str(prof_file))
    monkeypatch.setenv("DOTF_HANDLERS_DIR", str(handlers))

    proc = subprocess.run(
        ["bash", str(ROOT / "bin" / "dotf"), "demo", "-d"],
        cwd=str(ROOT),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    # Must NOT fail with non-TTY confirmation error; must fail on missing extra_configs target.
    assert "非 TTY" not in proc.stderr
    assert "config (sidecar): 目标不存在" in proc.stdout, proc.stdout + proc.stderr
    assert proc.returncode != 0
    state_dir = tmp_home / ".local" / "state" / "dotf"
    assert not (state_dir / "last-run.json").exists()
    assert not (state_dir / "runs").exists()


def test_protective_pull_does_not_pop_unrelated_stash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dotf_cli import commands

    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True)

    # Create a pre-existing user stash.
    (repo / "README.md").write_text("user-wip\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "stash", "push", "-m", "user-manual-stash"], check=True, capture_output=True)
    # Create an untracked file only.
    (repo / "untracked.tmp").write_text("scratch\n", encoding="utf-8")

    monkeypatch.setattr(commands, "REPO_ROOT", repo)
    commands._protective_pull()

    stashes = subprocess.run(
        ["git", "-C", str(repo), "stash", "list"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "user-manual-stash" in stashes
    assert (repo / "untracked.tmp").read_text(encoding="utf-8") == "scratch\n"
    assert (repo / "README.md").read_text(encoding="utf-8") == "v1\n"


def test_backup_retention_prunes_oldest_runs_and_keeps_active_run(tmp_path: Path) -> None:
    from dotf_core import backup

    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    for i in range(backup.MAX_RETAINED_BACKUPS + 5):
        d = backup_root / f"run-{i:04d}"
        d.mkdir()
        (d / "f").write_text("x", encoding="utf-8")
        os.utime(d, (1_700_000_000 + i, 1_700_000_000 + i))

    backup._prune_old_backups(backup_root, keep_run_id="run-0000")
    remaining = sorted(p.name for p in backup_root.iterdir())
    assert len(remaining) == backup.MAX_RETAINED_BACKUPS
    assert "run-0000" in remaining
    assert "run-0001" not in remaining
    assert f"run-{backup.MAX_RETAINED_BACKUPS + 4:04d}" in remaining


def test_tui_state_detects_repo_source_drift_via_config_audit(
    tmp_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotf_core import config_audit, config_deploy
    from dotf_tui import state as tui_state

    # Deploy git module cleanly into tmp_home, then simulate source-side drift.
    state_home = tmp_home / ".local" / "state"
    mod = next(m for m in modules.load_registry() if m["name"] == "git")
    res = config_deploy.deploy_config(
        mod, repo_root=ROOT, home=tmp_home, state_home=state_home, run_id="tui-drift-1"
    )
    assert res.status == "changed"

    clean_rows = {row.name: row for row in tui_state.load_modules(ROOT, state_home=state_home)}
    assert clean_rows["git"].drift == "unchanged"

    orig_audit = config_audit.audit_module

    def fake_audit(m, **kwargs):
        if m["name"] == "git":
            return config_audit.ConfigModuleAudit("git", "changed", str(tmp_home / ".config" / "git"))
        return orig_audit(m, **kwargs)

    monkeypatch.setattr(config_audit, "audit_module", fake_audit)
    drifted_rows = {row.name: row for row in tui_state.load_modules(ROOT, state_home=state_home)}
    assert drifted_rows["git"].drift == "changed"
