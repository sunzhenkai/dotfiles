"""Read-only state fusion for the TUI manager.

Composes three sources without writing any of them:
- ``modules-state.yaml`` for module install / config facts (owned by this change)
- ``agents-manifest.json`` for config hash / target / mode (owned by ``agents``)
- ``agents/env/overlay.*.yaml`` for the Skill Desired Set (owned by ``agents``)
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

import sys

from dotf_core import modules_state
from dotf_core.overlays import catalog_from_repo, load_overlays  # noqa: F401  (lazy)
from dotf_core.paths import dotf_state_dir

# scripts/agents/ is a flat module directory (no __init__.py); expose it for
# desired_set / overlays / managed_status lazy imports below.
_AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
if str(_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENTS_DIR))


@dataclass(frozen=True, slots=True)
class ModuleRow:
    name: str
    capabilities: tuple[str, ...]  # subset of ("install", "config", "doctor", "uninstall")
    installed: bool
    configured: bool
    last_install_at: str | None
    last_config_at: str | None
    version: str | None
    path: str | None
    drift: Literal["unchanged", "changed", "missing", "conflict", "permission", "unknown"]
    installed_unknown: bool
    configured_unknown: bool

    @property
    def status_text(self) -> str:
        if self.installed_unknown and self.configured_unknown:
            return "unknown"
        parts: list[str] = []
        if self.installed:
            parts.append("installed")
        if self.configured:
            parts.append("configured")
        if not parts:
            return "unknown"
        return "+".join(parts)

    @property
    def drift_text(self) -> str:
        return self.drift if self.drift != "unchanged" else ""

    @property
    def actions_text(self) -> str:
        icons = {
            "install": "I",
            "config": "C",
            "doctor": "D",
            "uninstall": "U",
            "deconfig": "X",
        }
        return "".join(icons[c] for c in self.capabilities if c in icons)


@dataclass(frozen=True, slots=True)
class SkillRow:
    skill_id: str
    source: Literal["desired", "available", "disabled"]
    in_desired: bool

    @property
    def status_text(self) -> str:
        return self.source

    @property
    def actions_text(self) -> str:
        return "A" if self.in_desired else "a/X"


@dataclass(frozen=True, slots=True)
class InstructionsRow:
    target_id: str
    drift: Literal["unchanged", "changed", "missing", "stale", "conflict", "permission", "unknown"]

    @property
    def drift_text(self) -> str:
        return self.drift if self.drift != "unchanged" else ""


def _manifest_drift(manifest_status: str) -> str:
    if manifest_status in {"unchanged", "changed", "missing", "conflict", "permission"}:
        return manifest_status
    return "unknown"


def _manifest_status_for_module(
    module: str,
    manifest_path: Path,
    owner_prefix: str,
) -> str:
    import hashlib

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return "unknown"
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return "unknown"
    owner_match = f"{owner_prefix}:{module}"
    owners = [
        it
        for it in items
        if isinstance(it, dict)
        and (
            it.get("owner") == owner_match
            or str(it.get("owner", "")).startswith(f"{owner_match}:")
        )
    ]
    if not owners:
        return "missing"
    statuses: set[str] = set()
    for it in owners:
        if "status" in it:
            statuses.add(str(it["status"]))
            continue
        target_raw = it.get("target")
        installed_hash = it.get("installed_hash")
        if not isinstance(target_raw, str) or not target_raw:
            statuses.add("unknown")
            continue
        target = Path(target_raw)
        try:
            st = target.lstat()
        except FileNotFoundError:
            statuses.add("missing")
            continue
        except OSError:
            statuses.add("unknown")
            continue
        import stat as stat_mod

        if not stat_mod.S_ISREG(st.st_mode):
            statuses.add("conflict")
            continue
        if isinstance(installed_hash, str) and installed_hash:
            try:
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
            except OSError:
                statuses.add("unknown")
                continue
            if digest != installed_hash:
                statuses.add("changed")
                continue
        statuses.add("unchanged")
    for candidate in ("conflict", "changed", "missing", "permission", "unknown"):
        if candidate in statuses:
            return candidate
    return "unchanged"


def _audit_config_drift(
    mod: dict,
    *,
    root: Path,
    home: Path,
    state_home: Path | None,
    manifest_status: str,
) -> str:
    """Fuse manifest target check with declarative config_audit so repo-source edits surface."""
    name = str(mod["name"])
    if name == "agents":
        try:
            from managed_status import inspect_agents_manifest

            return inspect_agents_manifest(home=home, state_home=state_home).status
        except Exception:
            return manifest_status

    try:
        from dotf_core import config_audit

        audit = config_audit.audit_module(
            mod,
            repo_root=root,
            home=home,
            state_home=state_home,
            include_absent=False,
        )
    except Exception:
        return manifest_status

    if audit.status == "skipped":
        return manifest_status
    if audit.status in {"conflict", "migration"}:
        return "conflict"
    if audit.status == "changed":
        return "changed"
    if audit.status == "unchanged":
        return manifest_status if manifest_status in {"conflict", "permission"} else "unchanged"
    return manifest_status


def load_modules(root: Path, *, state_home: Path | None = None) -> list[ModuleRow]:
    """Build a module row for every applicable module.

    ``state_home`` defaults to ``XDG_STATE_HOME`` (or ``~/.local/state``).
    """
    from dotf_core import registry as mods

    registry = mods.load_registry()
    os_id = mods.detect_os()
    records = modules_state.load_state(state_home=state_home)
    home = Path(os.environ.get("HOME", str(Path.home()))).expanduser().absolute()
    manifest_path = dotf_state_dir(state_home=state_home) / "config-manifest.json"

    rows: list[ModuleRow] = []
    for mod in mods.filter_modules(registry, os_id=os_id):
        name = str(mod["name"])
        capabilities: list[str] = []
        if mods.has_install(mod):
            capabilities.append("install")
        if mods.has_config(mod):
            capabilities.append("config")
        if mods.has_doctor(mod):
            capabilities.append("doctor")
        if mods.has_uninstall(mod):
            capabilities.append("uninstall")
        # deconfig is implicit whenever config is declared
        if mods.has_config(mod):
            capabilities.append("deconfig")

        record = records.get(name)
        installed = bool(record and record.installed)
        configured = bool(record and record.configured)
        installed_unknown = record is None
        configured_unknown = record is None
        if mods.has_config(mod):
            manifest_status = _manifest_status_for_module(name, manifest_path, owner_prefix="config")
            drift = _audit_config_drift(
                mod,
                root=root,
                home=home,
                state_home=state_home,
                manifest_status=manifest_status,
            )
        else:
            drift = "unchanged"

        rows.append(
            ModuleRow(
                name=name,
                capabilities=tuple(capabilities),
                installed=installed,
                configured=configured,
                last_install_at=(record.last_install_at if record else None),
                last_config_at=(record.last_config_at if record else None),
                version=(record.version if record else None),
                path=(record.path if record else None),
                drift=_manifest_drift(drift),
                installed_unknown=installed_unknown,
                configured_unknown=configured_unknown,
            )
        )
    return rows


def load_instructions(root: Path) -> list[InstructionsRow]:
    """Build one row per managed global-AGENTS.md target via the instruction planner.

    Reuse the instruction planner (same source of truth as doctor); never
    approximate manifest/target drift from raw manifest fields.
    """
    try:
        from instructions import compile_instructions_plan

        # Strict policies: the panel reports raw drift, not what a sync would
        # auto-resolve by backup.
        plan = compile_instructions_plan(root, on_conflict="block", on_takeover="skip")
    except Exception:
        return [InstructionsRow(target_id="planner", drift="unknown")]
    rows: list[InstructionsRow] = []
    for op in plan.operations:
        if op.expected is not None:
            owner = op.expected.owner
        elif op.prior is not None:
            owner = op.prior.owner
        else:
            owner = ""
        target_id = owner.removeprefix("agents:instructions:") or op.target
        if op.state == "conflict":
            drift: str = "conflict"
        elif op.state == "permission":
            drift = "permission"
        elif op.state == "prune":
            drift = "stale"
        elif op.state == "update":
            drift = "changed"
        elif op.state == "create" and op.actual_state == "missing":
            drift = "missing"
        else:
            drift = "unchanged"
        rows.append(InstructionsRow(target_id=target_id, drift=drift))  # type: ignore[arg-type]
    return rows


def load_skills(root: Path) -> list[SkillRow]:
    """Build a Skill row from approved + desired Skill ids, excluding OpenSpec skill."""
    from desired_set import approved_skill_ids, resolve_skill_desired_set

    listed = approved_skill_ids(root)
    try:
        desired = resolve_skill_desired_set(root)
    except Exception:
        desired = frozenset()
    rows: list[SkillRow] = []
    for skill_id in sorted(item for item in listed if item != "openspec" and not item.startswith("openspec-")):
        in_desired = skill_id in desired
        source: Literal["desired", "available", "disabled"] = "desired" if in_desired else "available"
        rows.append(SkillRow(skill_id=skill_id, source=source, in_desired=in_desired))
    return rows


def load_journal_failures(state_home: Path | None = None) -> list[str]:
    """Return a deduplicated list of module names whose latest action was failed."""
    runs_dir = dotf_state_dir(state_home=state_home) / "runs"
    if not runs_dir.is_dir():
        return []
    latest_status: dict[str, str] = {}
    for path in sorted(runs_dir.glob("run-*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        actions = data.get("actions") if isinstance(data, dict) else None
        if not isinstance(actions, list):
            continue
        for action in reversed(actions):
            if not isinstance(action, dict):
                continue
            name = action.get("module")
            status = action.get("result_status")
            if isinstance(name, str) and name and name not in latest_status and isinstance(status, str):
                latest_status[name] = status
    return sorted(name for name, status in latest_status.items() if status == "failed")
