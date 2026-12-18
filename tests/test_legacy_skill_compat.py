"""Legacy machine zero-error compatibility tests for retired dotfiles skill distribution.

Covers the 3 mandatory protections when an existing machine upgrades dotfiles
after general skill distribution moved to `senv skill`:
1. `managed_runtime.prune_retired_manifest_owners()` releases retired skill
   owners from `agents-manifest.json` unconditionally without touching files on disk.
2. `managed_status.inspect_agents_manifest()` validates only live owners
   (`agents:instructions:*`, `agents:openspec:*`, `agents:claude-openspec:*`),
   ignoring retired skill owners even when modified by `senv` or deleted.
3. `overlays.load_overlays()` tolerates legacy `agents.enabled_skills` /
   `agents.disabled_skills` without consulting `skills.yaml`, and
   `overlays.lint_overlays(fix=True)` strips both deprecated keys cleanly;
   `modules.yaml` migrates `agents.config` from `agents-skills.yaml` to
   `agents-instructions.yaml` and prunes the old managed file cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "agents"))

from dotf_core import config_deploy, config_producers, registry  # noqa: E402
from dotf_core.overlays import (  # noqa: E402
    catalog_from_repo,
    lint_overlays,
    load_overlays,
    overlay_directory,
)
from managed_runtime import AGENTS_MANIFEST_NAME, prune_retired_manifest_owners  # noqa: E402
from managed_status import inspect_agents_manifest  # noqa: E402


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _item(owner: str, target: Path, digest: str, *, mode: int = 0o644) -> dict:
    return {
        "owner": owner,
        "target": str(target),
        "source_identity": f"test/{owner}",
        "expected_hash": digest,
        "installed_hash": digest,
        "strategy": "copy",
        "mode": mode,
        "run_id": "legacy-run",
        "sensitive": False,
    }


def _seed_legacy_agents_manifest(home: Path, state_home: Path) -> tuple[Path, dict[str, Path]]:
    """Create a realistic legacy agents-manifest.json mixing live and retired owners."""
    live_instruction = home / ".agents" / "AGENTS.md"
    live_openspec_shared = home / ".agents" / "skills" / "openspec-propose" / "SKILL.md"
    live_openspec_claude = home / ".claude" / "skills" / "openspec-propose" / "SKILL.md"

    retired_first_party = home / ".agents" / "skills" / "dotfiles" / "SKILL.md"
    retired_claude_first = home / ".claude" / "skills" / "dotfiles" / "SKILL.md"
    retired_third_party = home / ".agents" / "skills" / "taskrail" / "SKILL.md"
    retired_claude_third = home / ".claude" / "skills" / "taskrail" / "SKILL.md"
    retired_kiro = home / ".kiro" / "skills" / "taskrail" / "SKILL.md"

    files = {
        "live_instruction": live_instruction,
        "live_openspec_shared": live_openspec_shared,
        "live_openspec_claude": live_openspec_claude,
        "retired_first_party": retired_first_party,
        "retired_claude_first": retired_claude_first,
        "retired_third_party": retired_third_party,
        "retired_claude_third": retired_claude_third,
        "retired_kiro": retired_kiro,
    }

    items: list[dict] = []
    specs = [
        ("agents:instructions:agents", live_instruction, b"# global instructions\n"),
        ("agents:openspec:openspec-propose", live_openspec_shared, b"# openspec shared\n"),
        ("agents:claude-openspec:openspec-propose", live_openspec_claude, b"# openspec claude\n"),
        ("agents:skill:dotfiles", retired_first_party, b"# old dotf dotfiles skill\n"),
        ("agents:claude-skill:dotfiles", retired_claude_first, b"# old dotf claude dotfiles\n"),
        ("agents:third-party:taskrail", retired_third_party, b"# old dotf taskrail\n"),
        ("agents:claude-third-party:taskrail", retired_claude_third, b"# old dotf claude taskrail\n"),
        ("agents:kiro-third-party:taskrail", retired_kiro, b"# old kiro taskrail\n"),
    ]
    for owner, path, content in specs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o644)
        items.append(_item(owner, path, _sha256(content)))

    # Simulate `senv skill apply --adopt` overwriting retired skill files on disk,
    # and kiro file being deleted on disk.
    retired_first_party.write_bytes(b"# now managed by senv (modified content)\n")
    retired_third_party.write_bytes(b"# taskrail updated by senv\n")
    retired_kiro.unlink()

    manifest_file = state_home / "dotf" / AGENTS_MANIFEST_NAME
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "managed-manifest",
                "generated_at": "2026-12-01T00:00:00Z",
                "items": items,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(manifest_file, 0o600)
    return manifest_file, files


def test_inspect_agents_manifest_ignores_retired_skill_owners(tmp_home: Path) -> None:
    """Before re-running `dotf agents -c`, `dotf agents -d`/`dotf status` must stay clean."""
    state_home = tmp_home / ".local" / "state"
    _seed_legacy_agents_manifest(tmp_home, state_home)

    status = inspect_agents_manifest(home=tmp_home, state_home=state_home)
    assert status.status == "unchanged", status.message
    assert status.managed_count == 3


def test_inspect_agents_manifest_still_detects_live_owner_drift(tmp_home: Path) -> None:
    """Skipping retired owners must not mask drift in live instructions/openspec owners."""
    state_home = tmp_home / ".local" / "state"
    _, files = _seed_legacy_agents_manifest(tmp_home, state_home)

    files["live_instruction"].write_bytes(b"# locally modified instruction\n")
    status = inspect_agents_manifest(home=tmp_home, state_home=state_home)
    assert status.status == "changed"
    assert str(files["live_instruction"]) in status.message


def test_prune_retired_manifest_owners_releases_all_retired_skills_and_keeps_disk_files(
    tmp_home: Path,
) -> None:
    """Retired skill owners are dropped from manifest even while disk files remain intact."""
    state_home = tmp_home / ".local" / "state"
    manifest_file, files = _seed_legacy_agents_manifest(tmp_home, state_home)

    count, pruned_targets = prune_retired_manifest_owners(home=tmp_home, state_home=state_home)
    assert count == 5
    assert set(pruned_targets) == {
        str(files["retired_first_party"]),
        str(files["retired_claude_first"]),
        str(files["retired_third_party"]),
        str(files["retired_claude_third"]),
        str(files["retired_kiro"]),
    }

    # Only live owners remain in agents-manifest.json
    remaining = json.loads(manifest_file.read_text(encoding="utf-8"))["items"]
    assert {item["owner"] for item in remaining} == {
        "agents:instructions:agents",
        "agents:openspec:openspec-propose",
        "agents:claude-openspec:openspec-propose",
    }

    # Disk files owned by senv MUST NOT be deleted or overwritten!
    assert files["retired_first_party"].read_bytes() == b"# now managed by senv (modified content)\n"
    assert files["retired_claude_first"].read_bytes() == b"# old dotf claude dotfiles\n"
    assert files["retired_third_party"].read_bytes() == b"# taskrail updated by senv\n"
    assert files["retired_claude_third"].read_bytes() == b"# old dotf claude taskrail\n"

    # Second run is a no-op
    assert prune_retired_manifest_owners(home=tmp_home, state_home=state_home) == (0, ())


def test_legacy_overlay_skill_keys_tolerated_on_load_and_stripped_by_lint_fix(
    tmp_home: Path,
) -> None:
    """Old machines with enabled_skills/disabled_skills must load cleanly and lint --fix strips them."""
    overlay_path = overlay_directory(tmp_home) / "00-local.yaml"
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    overlay_path.write_text(
        "schema_version: 1\n"
        "kind: dotf-overlay\n"
        "agents:\n"
        "  profile: coding\n"
        "  enabled_skills:\n"
        "    - frontend-slides\n"
        "    - openspec-propose\n"
        "  disabled_skills:\n"
        "    - mattpocock-removed\n"
        "codex:\n"
        "  local_toml: |\n"
        '    [projects."/tmp/work"]\n'
        '    trust_level = "trusted"\n',
        encoding="utf-8",
    )

    catalog = catalog_from_repo(ROOT)
    loaded = load_overlays(repo_root=ROOT, catalog=catalog, home=tmp_home, include_legacy=False)
    assert loaded.agents["profile"] == "coding"
    assert '/tmp/work' in (loaded.codex_local_toml or "")

    # lint without --fix reports both deprecated keys
    issues, fixed = lint_overlays(ROOT, home=tmp_home, fix=False)
    assert len(issues) == 2
    assert any("enabled_skills" in issue for issue in issues)
    assert any("disabled_skills" in issue for issue in issues)
    assert fixed == []

    # lint --fix strips both keys, keeps profile + codex, and writes a backup
    issues_fix, fixed_files = lint_overlays(ROOT, home=tmp_home, fix=True)
    assert len(issues_fix) == 2
    assert fixed_files == [overlay_path]
    assert list(overlay_path.parent.glob("00-local.yaml.bak-*"))

    cleaned = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
    assert cleaned["agents"] == {"profile": "coding"}
    assert "enabled_skills" not in cleaned["agents"]
    assert "disabled_skills" not in cleaned["agents"]
    assert '/tmp/work' in cleaned["codex"]["local_toml"]

    # Re-running lint reports 0 issues
    assert lint_overlays(ROOT, home=tmp_home, fix=False) == ([], [])


def test_legacy_agents_config_prunes_old_agents_skills_yaml_and_deploys_instructions(
    tmp_home: Path,
) -> None:
    """Migrating modules.yaml agents.config auto-prunes old agents-skills.yaml cleanly."""
    state_home = tmp_home / ".local" / "state"
    old_target = tmp_home / ".config" / "dotf" / "managed" / "agents-skills.yaml"
    old_target.parent.mkdir(parents=True, exist_ok=True)
    old_bytes = b"version: 3\ngroups: {}\n"
    old_target.write_bytes(old_bytes)
    old_target.chmod(0o600)

    config_manifest = state_home / "dotf" / "config-manifest.json"
    config_manifest.parent.mkdir(parents=True, exist_ok=True)
    config_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "managed-manifest",
                "generated_at": "2026-12-01T00:00:00Z",
                "items": [
                    {
                        "owner": "config:agents",
                        "target": str(old_target),
                        "source_identity": "agents/skills.yaml",
                        "expected_hash": _sha256(old_bytes),
                        "installed_hash": _sha256(old_bytes),
                        "strategy": "render",
                        "mode": 0o600,
                        "run_id": "legacy-run",
                        "sensitive": True,
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(config_manifest, 0o600)

    mod = registry.find_module(registry.load_registry(ROOT / "modules.yaml"), "agents")
    assert mod is not None
    producer = config_producers.producer_for("agents", repo_root=ROOT, home=tmp_home)
    result = config_deploy.deploy_config(
        mod,
        repo_root=ROOT,
        home=tmp_home,
        state_home=state_home,
        producer=producer,
    )
    assert result.status == "changed"
    assert result.pruned == 1
    assert not old_target.exists()
    new_target = tmp_home / ".config" / "dotf" / "managed" / "agents-instructions.yaml"
    assert new_target.is_file()
    assert new_target.read_bytes() == (ROOT / "agents" / "instructions" / "install.yaml").read_bytes()


def test_sync_all_end_to_end_prunes_retired_manifest_without_touching_senv_skills(
    tmp_home: Path,
) -> None:
    """Running `dotf agents -c --yes` on a legacy home releases retired owners and leaves senv files intact."""
    state_home = tmp_home / ".local" / "state"
    manifest_file, files = _seed_legacy_agents_manifest(tmp_home, state_home)

    env = os.environ.copy()
    env["HOME"] = str(tmp_home)
    env["XDG_CONFIG_HOME"] = str(tmp_home / ".config")
    env["XDG_STATE_HOME"] = str(state_home)
    env["XDG_CACHE_HOME"] = str(tmp_home / ".cache")
    proc = subprocess.run(
        ["bash", str(ROOT / "bin" / "dotf"), "agents", "-c", "--yes"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Retired skill files on disk remain completely untouched
    assert files["retired_first_party"].read_bytes() == b"# now managed by senv (modified content)\n"
    assert files["retired_third_party"].read_bytes() == b"# taskrail updated by senv\n"
    # Manifest no longer lists any retired skill owners
    items = json.loads(manifest_file.read_text(encoding="utf-8"))["items"]
    owners = {item["owner"] for item in items}
    assert not any(
        owner.startswith(("agents:skill:", "agents:claude-skill:", "agents:third-party:", "agents:claude-third-party:", "agents:kiro-"))
        for owner in owners
    )
    # inspect_agents_manifest is clean
    status = inspect_agents_manifest(home=tmp_home, state_home=state_home)
    assert status.status == "unchanged", status.message
