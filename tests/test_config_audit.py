"""Contracts for read-only module config reconciliation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from conftest import run_dotf
from dotf_core.config_audit import audit_entries, audit_module
from dotf_core.config_deploy import apply_config_plan, compile_config_plan


def _module(source: Path, target: Path) -> dict[str, Any]:
    return {
        "name": "fixture",
        "config": {
            "source": str(source),
            "target": str(target),
            "strategy": "copy",
            "writable": True,
            "sensitive": False,
            "target_mode": "0755",
            "preserve": [],
            "exclude": [],
        },
    }


def _roots(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    state = home / ".state"
    source = repo / "config"
    target = home / ".config" / "fixture"
    source.mkdir(parents=True)
    home.mkdir()
    (source / "one.toml").write_text("value = 1\n", encoding="utf-8")
    return repo, home, state, source, target


def test_audit_skips_absent_target_unless_explicit(tmp_path: Path) -> None:
    repo, home, state, _source, target = _roots(tmp_path)
    module = _module(repo / "config", target)

    skipped = audit_module(module, repo_root=repo, home=home, state_home=state)
    assert skipped.status == "skipped"
    assert list(audit_entries([skipped])) == []

    included = audit_module(
        module, repo_root=repo, home=home, state_home=state, include_absent=True
    )
    assert included.status == "changed"
    entries = list(audit_entries([included]))
    assert entries[0]["state"] == "changed"
    assert any(entry["state"] == "missing" for entry in entries[1:])
    assert not target.exists()
    assert not state.exists()


def test_audit_detects_source_drift_without_writing(tmp_path: Path) -> None:
    repo, home, state, source, target = _roots(tmp_path)
    module = _module(source, target)
    plan = compile_config_plan(module, repo_root=repo, home=home, state_home=state)
    apply_config_plan(plan, repo_root=repo, home=home, state_home=state, run_id="run-1")

    clean = audit_module(module, repo_root=repo, home=home, state_home=state)
    assert clean.status == "unchanged"
    assert [entry["state"] for entry in audit_entries([clean])] == ["ok"]

    (source / "one.toml").write_text("value = 2\n", encoding="utf-8")
    drift = audit_module(module, repo_root=repo, home=home, state_home=state)
    assert drift.status == "changed"
    entries = list(audit_entries([drift]))
    assert any(
        entry["path"] == "one.toml" and entry["state"] == "stale" for entry in entries
    )
    # Audit is read-only: the deployed file still has the old content.
    assert (target / "one.toml").read_text(encoding="utf-8") == "value = 1\n"


def test_legacy_directory_symlink_is_separate_migration(tmp_path: Path) -> None:
    repo, home, state, source, target = _roots(tmp_path)
    target.parent.mkdir(parents=True)
    os.symlink(source, target, target_is_directory=True)

    audit = audit_module(
        _module(source, target), repo_root=repo, home=home, state_home=state
    )
    assert audit.status == "migration"
    assert target.is_symlink()


def test_cli_config_apply_only_named_module_then_check_is_clean(tmp_home: Path) -> None:
    before = run_dotf("config", "--check", "--modules", "git", "--format", "tsv")
    assert before.returncode == 0
    assert "CONFIGDRIFT\tgit\t(module)\tchanged\t" in before.stdout
    assert not (tmp_home / ".config" / "git").exists()

    applied = run_dotf("config", "--apply", "--modules", "git", "--yes")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert (tmp_home / ".config" / "git").is_dir()

    after = run_dotf("config", "--check", "--modules", "git", "--format", "tsv")
    assert after.returncode == 0
    assert after.stdout == "CONFIGDRIFT\tgit\t(module)\tok\t\n"


def test_cli_config_apply_with_on_conflict_and_takeover_backup(tmp_home: Path) -> None:
    target = tmp_home / ".config" / "git"
    target.mkdir(parents=True)
    (target / "gitconfig").write_text("[user]\n\tname = local-custom\n", encoding="utf-8")

    before = run_dotf("config", "--check", "--modules", "git", "--format", "tsv")
    assert "CONFIGDRIFT\tgit\t(module)\tconflict\t" in before.stdout

    applied = run_dotf(
        "config",
        "--apply",
        "--modules",
        "git",
        "--on-conflict",
        "backup",
        "--takeover",
        "backup",
        "--yes",
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr

    after = run_dotf("config", "--check", "--modules", "git", "--format", "tsv")
    assert after.returncode == 0
    assert after.stdout == "CONFIGDRIFT\tgit\t(module)\tok\t\n"

