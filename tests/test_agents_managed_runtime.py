"""First-party Agent runtime ownership, safety, reconcile, and allowlist tests."""

from __future__ import annotations

from dataclasses import dataclass
from io import StringIO
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "agents"))

from layouts import LAYOUTS, OPENSPEC_IDENTITY, identity_prefix, owner_prefix, skills_target  # noqa: E402
from managed_runtime import (  # noqa: E402
    AGENTS_MANIFEST_NAME,
    AgentRuntimeConflict,
    AgentRuntimeError,
    adoptable_equivalent,
    apply_skills_plan,
    compile_skills_plan,
    parse_on_conflict,
    parse_on_takeover,
    prune_retired_manifest_owners,
    skill_id_from_target,
)


def _render_skill_bytes(skill_dir: Path, _skill_id: str) -> bytes:
    content = (skill_dir / "SKILL.md").read_bytes()
    return content if content.endswith(b"\n") else content + b"\n"


@dataclass
class _RunResult:
    returncode: int
    stdout: str
    stderr: str


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    skill = repo / "agents" / "skills" / "demo"
    (skill / "references").mkdir(parents=True)
    (skill / "scripts").mkdir()
    (skill / "patches").mkdir()
    (skill / "evals").mkdir()
    (skill / "experience").mkdir()
    (skill / "evolutions").mkdir()
    (skill / "authoring").mkdir()
    (repo / "agents" / "runtime.yaml").write_text(
        "version: 1\nskills:\n  files: [SKILL.md]\n"
        "  sidecars: [references, scripts]\n"
        "  excluded: [patches, evals, experience, evolutions, authoring]\n",
        encoding="utf-8",
    )
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\nbody\n", encoding="utf-8"
    )
    (skill / "references" / "guide.md").write_text("guide\n", encoding="utf-8")
    (skill / "scripts" / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    for name in ("patches", "evals", "experience", "evolutions", "authoring"):
        (skill / name / "private.txt").write_text(name, encoding="utf-8")
    return repo


def _run(
    repo: Path,
    home: Path,
    *,
    dry_run: bool = False,
    on_conflict: str | None = None,
    on_takeover: str | None = None,
    verbose: bool = False,
) -> _RunResult:
    """Exercise managed_runtime across live layouts (SHARED + CLAUDE)."""
    out = StringIO()
    err = StringIO()
    state = home / ".state"
    try:
        conflict = parse_on_conflict(on_conflict)
        takeover = parse_on_takeover(on_takeover)
    except AgentRuntimeError as exc:
        err.write(f"error: {exc}\n")
        return _RunResult(1, out.getvalue(), err.getvalue())

    rc = 0
    for layout in LAYOUTS:
        dest = skills_target(layout, home)
        try:
            plan = compile_skills_plan(
                repo,
                _render_skill_bytes,
                home=home,
                state_home=state,
                target_root=dest,
                owner_prefix=owner_prefix(layout, "openspec"),
                identity_prefix=identity_prefix(layout, OPENSPEC_IDENTITY),
                on_conflict=conflict,
                on_takeover=takeover,
            )
        except (AgentRuntimeError, OSError, ValueError) as exc:
            err.write(f"error: {layout.label}: {exc}\n")
            rc = 1
            continue

        adoptable = {item.target for item in adoptable_equivalent(plan)}
        blocking = [item for item in plan.conflicts if item.target not in adoptable]
        if verbose:
            for op in plan.operations:
                if op.remediated:
                    out.write(f"  + {op.target} (overwrite, backup)\n")
        for op in blocking:
            out.write(f"  ✗ {op.target}: {op.conflict or 'conflict'}\n")
        if dry_run:
            if blocking:
                rc = 1
            continue
        if plan.manifest_status == "malformed":
            err.write(f"error: {layout.label}: agents manifest is malformed or incompatible\n")
            rc = 1
            continue
        try:
            result = apply_skills_plan(plan, _render_skill_bytes)
        except (AgentRuntimeConflict, AgentRuntimeError, OSError) as exc:
            err.write(f"error: {layout.label}: {exc}\n")
            rc = 1
            continue
        skipped = result.skipped_skills
        out.write(
            f"  done {layout.label}: changed={result.changed} pruned={result.pruned} "
            f"unchanged={result.unchanged}"
            + (f" skipped={','.join(skipped)}" if skipped else "")
            + "\n"
        )
        if skipped:
            rc = 1
    return _RunResult(rc, out.getvalue(), err.getvalue())


def _manifest(home: Path) -> Path:
    return home / ".state" / "dotf" / AGENTS_MANIFEST_NAME


def _backups(home: Path, *relative: str) -> list[Path]:
    """Backups keep the run id and suffix the leaf with its content digest."""
    root = home / ".state" / "dotf" / "backups"
    if not root.is_dir():
        return []
    pattern = "*/" + "/".join((*relative[:-1], relative[-1] + ".*"))
    return sorted(root.glob(pattern))


def test_manifest_permissions_records_and_idempotence(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    first = _run(repo, home)
    assert first.returncode == 0, first.stderr + first.stdout
    manifest = _manifest(home)
    before = manifest.stat().st_mtime_ns
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert manifest.stat().st_mode & 0o777 == 0o600
    assert manifest.parent.stat().st_mode & 0o777 == 0o700
    assert data["schema_version"] == 1
    assert {item["owner"] for item in data["items"]} == {
        "agents:openspec:demo",
        "agents:claude-openspec:demo",
    }
    assert all(item["expected_hash"] == item["installed_hash"] for item in data["items"])
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    target_before = target.stat().st_mtime_ns
    second = _run(repo, home)
    assert second.returncode == 0, second.stderr + second.stdout
    assert "done skills: changed=0" in second.stdout
    assert "done claude skills: changed=0" in second.stdout
    assert manifest.stat().st_mtime_ns == before
    assert target.stat().st_mtime_ns == target_before


def test_retired_layout_rows_are_pruned_unconditionally_without_deleting_files(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    manifest = _manifest(home)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    template = dict(data["items"][0])
    missing_target = home / ".kiro" / "skills" / "agent-roster" / "SKILL.md"
    kept_target = home / ".kiro" / "skills" / "agent-roster" / "scripts" / "delegate.py"
    kept_target.parent.mkdir(parents=True)
    kept_target.write_text("#!/bin/sh\n", encoding="utf-8")
    data["items"].append(
        {**template, "owner": "agents:kiro-third-party:agent-roster", "target": str(missing_target)}
    )
    data["items"].append(
        {**template, "owner": "agents:kiro-third-party:agent-roster", "target": str(kept_target)}
    )
    manifest.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(manifest, 0o600)

    state = home / ".state"
    count, targets = prune_retired_manifest_owners(home=home, state_home=state)
    assert count == 2
    assert set(targets) == {str(missing_target), str(kept_target)}
    remaining = {item["target"] for item in json.loads(manifest.read_text(encoding="utf-8"))["items"]}
    assert remaining == {item["target"] for item in data["items"]} - {str(missing_target), str(kept_target)}
    # Existing disk file is preserved untouched!
    assert kept_target.is_file() and kept_target.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert manifest.stat().st_mode & 0o777 == 0o600
    assert prune_retired_manifest_owners(home=home, state_home=state) == (0, ())


def test_dry_run_is_side_effect_free(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = _run(repo, home, dry_run=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert not (home / ".agents").exists()
    assert not (home / ".state").exists()


def test_malformed_manifest_degrades_without_prune_or_overwrite(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    target.write_text("local\n", encoding="utf-8")
    manifest = _manifest(home)
    manifest.write_text('{"schema_version": 99}\n', encoding="utf-8")
    before = manifest.read_bytes()
    result = _run(repo, home)
    assert result.returncode != 0
    assert "malformed" in result.stderr
    assert target.read_text(encoding="utf-8") == "local\n"
    assert manifest.read_bytes() == before


def test_owned_drift_backs_up_and_continues_by_default(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    installed = target.read_bytes()
    target.write_text("local edit\n", encoding="utf-8")
    result = _run(repo, home, verbose=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "(overwrite, backup)" in result.stdout
    assert target.read_bytes() == installed
    saved = _backups(home, ".agents", "skills", "demo", "SKILL.md")
    assert len(saved) == 1, saved
    assert saved[0].read_text(encoding="utf-8") == "local edit\n"


def test_on_conflict_block_still_blocks_owned_drift(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    target.write_text("local edit\n", encoding="utf-8")
    result = _run(repo, home, on_conflict="block")
    assert result.returncode != 0
    assert "owned target was modified locally" in result.stdout
    assert target.read_text(encoding="utf-8") == "local edit\n"
    assert _backups(home, ".agents", "skills", "demo", "SKILL.md") == []


def test_identity_mismatch_with_drift_backs_up_and_continues(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    installed = target.read_bytes()
    target.write_text("local edit\n", encoding="utf-8")

    # Simulate a lock move: the recorded ownership identity no longer matches
    # the plan while the target was edited locally.
    manifest = _manifest(home)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    item = next(entry for entry in data["items"] if entry["target"] == str(target))
    item["source_identity"] = "agents/skills@old-lock/demo/SKILL.md"
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    manifest.chmod(0o600)

    result = _run(repo, home)
    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == installed
    saved = _backups(home, ".agents", "skills", "demo", "SKILL.md")
    assert len(saved) == 1, saved
    assert saved[0].read_text(encoding="utf-8") == "local edit\n"
    current = json.loads(manifest.read_text(encoding="utf-8"))
    updated = next(entry for entry in current["items"] if entry["target"] == str(target))
    assert updated["source_identity"] == "openspec-cli/demo/SKILL.md"


def test_identity_mismatch_with_drift_blocks_under_block_policy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    target.write_text("local edit\n", encoding="utf-8")
    manifest = _manifest(home)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    item = next(entry for entry in data["items"] if entry["target"] == str(target))
    item["source_identity"] = "agents/skills@old-lock/demo/SKILL.md"
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    manifest.chmod(0o600)

    result = _run(repo, home, on_conflict="block")
    assert result.returncode != 0
    assert "owned target was modified locally" in result.stdout

    # Different owner within the same prefix still triggers IDENTITY_MISMATCH under block policy.
    item["owner"] = "agents:openspec:other-owner"
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    manifest.chmod(0o600)
    owner_result = _run(repo, home, on_conflict="block")
    assert owner_result.returncode != 0
    assert "manifest ownership identity differs" in owner_result.stdout
    assert target.read_text(encoding="utf-8") == "local edit\n"


def test_on_conflict_backup_overwrites_drift_and_keeps_the_original(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    installed = target.read_bytes()
    target.write_text("local edit\n", encoding="utf-8")

    result = _run(repo, home, on_conflict="backup", verbose=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "(overwrite, backup)" in result.stdout
    assert target.read_bytes() == installed
    # The taken-over bytes are recoverable, not silently discarded.
    saved = _backups(home, ".agents", "skills", "demo", "SKILL.md")
    assert len(saved) == 1, saved
    assert saved[0].read_text(encoding="utf-8") == "local edit\n"
    # The overwrite is recorded as owned, so a later run is a no-op.
    again = _run(repo, home)
    assert again.returncode == 0, again.stderr + again.stdout
    assert "done skills: changed=0" in again.stdout


def test_on_conflict_backup_never_remediates_unsafe_or_malformed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0

    # A symlinked leaf inside target_root is safely unlinked (without touching outside)
    # under default backup policy, while --on-conflict=block preserves it.
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    outside = tmp_path / "outside"
    outside.write_text("outside\n", encoding="utf-8")
    target.unlink()
    target.symlink_to(outside)
    blocked = _run(repo, home, on_conflict="block")
    assert blocked.returncode != 0
    assert os.path.islink(target)
    assert outside.read_text(encoding="utf-8") == "outside\n"

    unlinked = _run(repo, home, on_conflict="backup")
    assert unlinked.returncode == 0, unlinked.stderr + unlinked.stdout
    assert not os.path.islink(target) and target.is_file()
    assert outside.read_text(encoding="utf-8") == "outside\n"

    # A symlinked target_root itself stays fail-closed even under backup policy.
    skills_root = home / ".agents" / "skills"
    shutil.rmtree(skills_root)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    skills_root.symlink_to(outside_dir, target_is_directory=True)
    root_link = _run(repo, home, on_conflict="backup")
    assert root_link.returncode != 0
    assert os.path.islink(skills_root)
    assert not (outside_dir / "demo").exists()

    # So does a manifest dotf cannot trust.
    skills_root.unlink()
    manifest = _manifest(home)
    manifest.write_text('{"schema_version": 99}\n', encoding="utf-8")
    before = manifest.read_bytes()
    malformed = _run(repo, home, on_conflict="backup")
    assert malformed.returncode != 0
    assert manifest.read_bytes() == before


def test_claude_reserved_skill_id_fails_closed(tmp_path: Path) -> None:
    """Claude Code owns ~/.claude/skills/synced and skips user skills there."""
    repo = _repo(tmp_path)
    reserved = repo / "agents" / "skills" / "synced"
    reserved.mkdir()
    (reserved / "SKILL.md").write_text(
        "---\nname: synced\ndescription: reserved\n---\nbody\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    home.mkdir()

    result = _run(repo, home)

    assert result.returncode != 0
    assert "reserved" in result.stderr
    assert not (home / ".claude" / "skills" / "synced").exists()


def test_identical_unowned_targets_are_adopted(tmp_path: Path) -> None:
    """A machine where npx skills installed the same bytes must still reconcile."""
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    installed = target.read_bytes()
    # Drop ownership, as if another installer had put these files there.
    _manifest(home).unlink()

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == installed
    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    assert {item["owner"] for item in data["items"]} == {
        "agents:openspec:demo",
        "agents:claude-openspec:demo",
    }


def test_intermediate_symlink_layout_is_not_adopted(tmp_path: Path) -> None:
    """A foreign cross-layout symlink unlinks only itself by default, and fails with symlink in strict mode.

    When a skill directory in one layout is itself a symlink to a sibling
    layout (for example `~/.claude/skills/demo` -> `~/.agents/skills/demo`),
    default takeover unlinks the symlink without touching the sibling layout's
    managed bytes and writes a real copy. Under `--takeover=skip`, it refuses
    with a symlink reason (never misreporting as unowned).
    """
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0

    shared_demo = home / ".agents" / "skills" / "demo"
    claude_demo = home / ".claude" / "skills" / "demo"
    managed = (shared_demo / "SKILL.md").read_bytes()

    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    data["items"] = [
        item for item in data["items"] if "/.claude/skills/demo/" not in item["target"]
    ]
    _manifest(home).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _manifest(home).chmod(0o600)
    shutil.rmtree(claude_demo)
    claude_demo.symlink_to(shared_demo, target_is_directory=True)

    strict = _run(repo, home, on_takeover="skip")
    assert strict.returncode != 0
    assert os.path.islink(claude_demo)
    assert "symlink" in strict.stdout
    assert "unowned" not in strict.stdout
    assert (shared_demo / "SKILL.md").read_bytes() == managed

    remediated = _run(repo, home)
    assert remediated.returncode == 0, remediated.stderr + remediated.stdout
    assert not os.path.islink(claude_demo) and claude_demo.is_dir()
    assert (claude_demo / "SKILL.md").read_bytes() == managed
    assert (shared_demo / "SKILL.md").read_bytes() == managed
    assert (shared_demo / "references" / "guide.md").read_bytes() == b"guide\n"
    assert (shared_demo / "scripts" / "run.sh").read_bytes() == b"#!/bin/sh\n"


def test_divergent_unowned_targets_taken_over_by_default(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    managed = target.read_bytes()
    target.write_text("someone else's version\n", encoding="utf-8")
    _manifest(home).unlink()

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == managed
    saved = _backups(home, ".agents", "skills", "demo", "SKILL.md")
    assert len(saved) == 1, saved
    assert saved[0].read_text(encoding="utf-8") == "someone else's version\n"
    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    assert any(item["owner"] == "agents:openspec:demo" for item in data["items"])


def test_takeover_skip_still_blocks_divergent_unowned(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    target.write_text("someone else's version\n", encoding="utf-8")
    _manifest(home).unlink()

    result = _run(repo, home, on_takeover="skip")

    assert result.returncode != 0
    assert "unowned" in result.stdout or "without agents ownership" in result.stdout
    assert "skipped=demo" in result.stdout or "demo (unowned)" in result.stdout
    assert target.read_text(encoding="utf-8") == "someone else's version\n"


def test_takeover_backup_adopts_divergent_unowned(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    managed = target.read_bytes()
    target.write_text("someone else's version\n", encoding="utf-8")
    _manifest(home).unlink()

    result = _run(repo, home, on_takeover="backup")

    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == managed
    assert _backups(home, ".agents", "skills", "demo", "SKILL.md")
    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    assert any(item["owner"] == "agents:openspec:demo" for item in data["items"])


def test_skill_conflict_does_not_block_sibling_skill(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    other = repo / "agents" / "skills" / "other"
    other.mkdir()
    (other / "SKILL.md").write_text(
        "---\nname: other\ndescription: other skill\n---\nother body\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0

    demo = home / ".agents" / "skills" / "demo" / "SKILL.md"
    demo.write_text("local fork\n", encoding="utf-8")
    # Drop ownership so demo is an Unowned Target; other stays owned.
    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    data["items"] = [item for item in data["items"] if "/demo/" not in item["target"]]
    _manifest(home).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    _manifest(home).chmod(0o600)

    # Bump other skill source so sync must update sibling layouts too.
    (other / "SKILL.md").write_text(
        "---\nname: other\ndescription: other skill\n---\nother body v2\n", encoding="utf-8"
    )

    result = _run(repo, home, on_conflict="block", on_takeover="skip")
    assert result.returncode != 0
    assert "demo" in result.stdout
    other_target = home / ".agents" / "skills" / "other" / "SKILL.md"
    assert other_target.is_file()
    assert "other body v2" in other_target.read_text(encoding="utf-8")
    assert demo.read_text(encoding="utf-8") == "local fork\n"


def test_unknown_on_conflict_policy_fails_closed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = _run(repo, home, on_conflict="overwrite")
    assert result.returncode != 0
    assert "unknown on-conflict policy" in result.stderr


def test_parent_and_leaf_symlink_attacks_are_preserved(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    # 1. Parent root symlink (~/.agents/skills -> outside) is always fail-closed.
    parent_home = tmp_path / "parent-home"
    parent_home.mkdir()
    parent_outside = tmp_path / "parent-outside"
    parent_outside.mkdir()
    (parent_home / ".agents").mkdir()
    (parent_home / ".agents" / "skills").symlink_to(parent_outside, target_is_directory=True)
    outside_sentinel = parent_outside / "sentinel"
    outside_sentinel.write_text("outside\n", encoding="utf-8")
    attacked_root = parent_home / ".agents" / "skills"
    link_before = os.readlink(attacked_root)
    result = _run(repo, parent_home)
    assert result.returncode != 0
    assert outside_sentinel.read_text(encoding="utf-8") == "outside\n"
    assert os.path.islink(attacked_root)
    assert os.readlink(attacked_root) == link_before
    assert not (parent_outside / "demo").exists()

    # 2. Leaf symlink inside target_root: preserved under strict --takeover=skip,
    # unlinked (without touching outside) under default backup policy.
    leaf_home = tmp_path / "leaf-home"
    leaf_home.mkdir()
    leaf_outside = tmp_path / "leaf-outside"
    leaf_outside.mkdir()
    target_dir = leaf_home / ".agents" / "skills" / "demo"
    target_dir.mkdir(parents=True)
    outside_file = leaf_outside / "victim"
    outside_file.write_text("outside\n", encoding="utf-8")
    attacked_leaf = target_dir / "SKILL.md"
    attacked_leaf.symlink_to(outside_file)

    strict = _run(repo, leaf_home, on_takeover="skip")
    assert strict.returncode != 0
    assert os.path.islink(attacked_leaf)
    assert outside_file.read_text(encoding="utf-8") == "outside\n"

    default_run = _run(repo, leaf_home)
    assert default_run.returncode == 0, default_run.stderr + default_run.stdout
    assert not os.path.islink(attacked_leaf) and attacked_leaf.is_file()
    assert outside_file.read_text(encoding="utf-8") == "outside\n"


def test_stale_sidecar_and_whole_skill_prune_when_unmodified(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    source = repo / "agents" / "skills" / "demo" / "references" / "guide.md"
    target = home / ".agents" / "skills" / "demo" / "references" / "guide.md"
    source.unlink()
    result = _run(repo, home)
    assert result.returncode == 0, result.stderr + result.stdout
    assert not target.exists()
    skill_source = repo / "agents" / "skills" / "demo"
    for path in sorted(skill_source.rglob("*"), key=lambda value: len(value.parts), reverse=True):
        if path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()
    skill_source.rmdir()
    result = _run(repo, home)
    assert result.returncode == 0, result.stderr + result.stdout
    assert not (home / ".agents" / "skills" / "demo").exists()


def test_stale_modified_file_backs_up_and_prunes_by_default(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    source = repo / "agents" / "skills" / "demo" / "references" / "guide.md"
    target = home / ".agents" / "skills" / "demo" / "references" / "guide.md"
    source.unlink()
    target.write_text("local edit\n", encoding="utf-8")

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert not target.exists()
    saved = _backups(home, ".agents", "skills", "demo", "references", "guide.md")
    assert len(saved) == 1, saved
    assert saved[0].read_text(encoding="utf-8") == "local edit\n"


def test_stale_modified_file_blocks_under_block_policy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    source = repo / "agents" / "skills" / "demo" / "references" / "guide.md"
    target = home / ".agents" / "skills" / "demo" / "references" / "guide.md"
    source.unlink()
    target.write_text("local edit\n", encoding="utf-8")

    result = _run(repo, home, on_conflict="block")

    assert result.returncode != 0
    assert "stale owned target was modified locally" in result.stdout
    assert target.read_text(encoding="utf-8") == "local edit\n"


def test_strict_policies_preserve_conflicts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    unowned = home / ".agents" / "skills" / "demo" / "SKILL.md"
    unowned.parent.mkdir(parents=True)
    unowned.write_text("unowned\n", encoding="utf-8")
    result = _run(repo, home, on_takeover="skip")
    assert result.returncode != 0
    assert unowned.read_text(encoding="utf-8") == "unowned\n"
    unowned.unlink()
    unowned.parent.rmdir()
    assert _run(repo, home).returncode == 0
    unowned.write_text("local\n", encoding="utf-8")
    result = _run(repo, home, on_conflict="block")
    assert result.returncode != 0
    assert unowned.read_text(encoding="utf-8") == "local\n"


def test_missing_owned_target_with_stale_identity_is_recreated(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0

    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    expected = target.read_bytes()
    target.unlink()

    manifest = _manifest(home)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    item = next(entry for entry in data["items"] if entry["target"] == str(target))
    item["source_identity"] = "agents/skills@old-lock/demo/SKILL.md"
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    manifest.chmod(0o600)

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == expected
    updated = json.loads(manifest.read_text(encoding="utf-8"))
    current = next(entry for entry in updated["items"] if entry["target"] == str(target))
    assert current["source_identity"] == "openspec-cli/demo/SKILL.md"


def test_locally_modified_to_new_expected_bytes_continues_by_default(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    skill = repo / "agents" / "skills" / "demo"
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\nnew body\n", encoding="utf-8"
    )
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    expected = _render_skill_bytes(skill, "demo")
    target.write_bytes(expected)
    result = _run(repo, home)
    assert result.returncode == 0, result.stderr + result.stdout
    assert target.read_bytes() == expected
    # The local bytes already equal the managed bytes: nothing unique to
    # preserve, so the write path short-circuits without a backup.
    assert _backups(home, ".agents", "skills", "demo", "SKILL.md") == []


def test_locally_modified_to_new_expected_bytes_blocks_under_block_policy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    skill = repo / "agents" / "skills" / "demo"
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\nnew body\n", encoding="utf-8"
    )
    target = home / ".agents" / "skills" / "demo" / "SKILL.md"
    expected = _render_skill_bytes(skill, "demo")
    target.write_bytes(expected)
    result = _run(repo, home, on_conflict="block")
    assert result.returncode != 0
    assert "modified locally" in result.stdout
    assert target.read_bytes() == expected


def test_runtime_allowlist_excludes_authoring_trees(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = _run(repo, home)
    assert result.returncode == 0, result.stderr + result.stdout
    installed = home / ".agents" / "skills" / "demo"
    assert (installed / "SKILL.md").is_file()
    assert (installed / "references" / "guide.md").is_file()
    assert (installed / "scripts" / "run.sh").is_file()
    for name in ("patches", "evals", "experience", "evolutions", "authoring"):
        assert not (installed / name).exists()


def test_concurrent_syncs_serialize_without_manifest_loss(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["XDG_STATE_HOME"] = str(home / ".state")
    env["PYTHONPATH"] = f"{ROOT / 'src'}:{ROOT / 'src' / 'agents'}"
    snippet = (
        "from pathlib import Path\n"
        "from layouts import LAYOUTS, OPENSPEC_IDENTITY, identity_prefix, owner_prefix, skills_target\n"
        "from managed_runtime import apply_skills_plan, compile_skills_plan\n"
        f"repo = Path({str(repo)!r})\n"
        f"home = Path({str(home)!r})\n"
        f"state = Path({str(home / '.state')!r})\n"
        "render = lambda d, _sid: (d / 'SKILL.md').read_bytes()\n"
        "for layout in LAYOUTS:\n"
        "    plan = compile_skills_plan(repo, render, home=home, state_home=state, target_root=skills_target(layout, home), owner_prefix=owner_prefix(layout, 'openspec'), identity_prefix=identity_prefix(layout, OPENSPEC_IDENTITY), on_conflict='backup', on_takeover='backup')\n"
        "    apply_skills_plan(plan, render)\n"
    )
    cmd = [sys.executable, "-c", snippet]
    one = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)
    two = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)
    out1, err1 = one.communicate(timeout=30)
    out2, err2 = two.communicate(timeout=30)
    assert one.returncode == 0, err1 + out1
    assert two.returncode == 0, err2 + out2
    data = json.loads(_manifest(home).read_text(encoding="utf-8"))
    assert len(data["items"]) == 6
    assert len({item["target"] for item in data["items"]}) == 6


def test_symlinked_lock_is_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    lock_dir = home / ".state" / "dotf"
    lock_dir.mkdir(parents=True)
    outside = tmp_path / "outside-lock"
    outside.write_text("outside\n", encoding="utf-8")
    (lock_dir / "agents-manifest.lock").symlink_to(outside)
    result = _run(repo, home)
    assert result.returncode != 0
    assert outside.read_text(encoding="utf-8") == "outside\n"


def test_duplicate_json_member_is_malformed_and_preserved(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    manifest = _manifest(home)
    duplicate = manifest.read_text(encoding="utf-8").replace(
        "{\n", '{\n  "schema_version": 1,\n', 1
    )
    assert duplicate.count('"schema_version"') == 2
    manifest.write_text(duplicate, encoding="utf-8")
    before = manifest.read_bytes()

    result = _run(repo, home)

    assert result.returncode != 0
    assert "malformed" in result.stderr
    assert manifest.read_bytes() == before


def test_manifest_mode_drift_is_repaired_without_rewrite(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    manifest = _manifest(home)
    manifest.chmod(0o644)
    before = (manifest.stat().st_ino, manifest.stat().st_mtime_ns, manifest.read_bytes())

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert manifest.stat().st_mode & 0o777 == 0o600
    assert (manifest.stat().st_ino, manifest.stat().st_mtime_ns, manifest.read_bytes()) == before


def test_owned_target_mode_drift_remediated_by_default(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = repo / "agents" / "skills" / "demo" / "scripts" / "run.sh"
    source.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "scripts" / "run.sh"
    target.chmod(0o777)

    result = _run(repo, home)

    assert result.returncode == 0, result.stderr + result.stdout
    assert target.stat().st_mode & 0o777 == 0o755
    # Content is identical; only the mode bit is repaired in place, so there is
    # nothing to back up.
    assert _backups(home, ".agents", "skills", "demo", "scripts", "run.sh") == []


def test_owned_target_mode_drift_blocks_under_block_policy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = repo / "agents" / "skills" / "demo" / "scripts" / "run.sh"
    source.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "scripts" / "run.sh"
    target.chmod(0o777)
    before = (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes())

    result = _run(repo, home, on_conflict="block")

    assert result.returncode != 0
    assert "mode was modified locally" in result.stdout
    assert target.stat().st_mode & 0o777 == 0o777
    assert (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes()) == before


def test_declared_source_mode_change_chmods_without_content_rewrite(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = repo / "agents" / "skills" / "demo" / "scripts" / "run.sh"
    source.chmod(0o644)
    home = tmp_path / "home"
    home.mkdir()
    assert _run(repo, home).returncode == 0
    target = home / ".agents" / "skills" / "demo" / "scripts" / "run.sh"
    before = (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes())
    source.chmod(0o755)

    changed = _run(repo, home)

    assert changed.returncode == 0, changed.stderr + changed.stdout
    assert "done skills: changed=1" in changed.stdout
    assert target.stat().st_mode & 0o777 == 0o755
    assert (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes()) == before
    manifest_item = next(
        item
        for item in json.loads(_manifest(home).read_text(encoding="utf-8"))["items"]
        if item["target"] == str(target)
    )
    assert manifest_item["mode"] == 0o755

    unchanged = _run(repo, home)
    assert unchanged.returncode == 0, unchanged.stderr + unchanged.stdout
    assert "done skills: changed=0" in unchanged.stdout
