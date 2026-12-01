"""Read-only drift audit for registry-driven module configuration.

The audit compiles the same plans used by config apply, but never creates
locks, directories, backups, or files. By default only modules whose target
already exists are included: reconciliation must not create configuration for
unused modules on a machine.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from . import registry
from .config_deploy import (
    ConfigDeployError,
    ConfigOperation,
    compile_config_plan,
    declarations_from_registry,
)
from .config_producers import producer_for
from .schemas import SchemaError


@dataclass(frozen=True, slots=True)
class ConfigModuleAudit:
    name: str
    status: str  # unchanged / changed / migration / conflict / skipped / error
    target: str
    operations: tuple[ConfigOperation, ...] = ()
    message: str = ""


def _modules(
    repo_root: Path, *, names: Iterable[str] = (), os_id: str | None = None
) -> list[Mapping[str, Any]]:
    modules = registry.load_registry(repo_root / "modules.yaml")
    errors = registry.validate_registry(
        modules,
        profiles_data=registry.load_profiles(repo_root / "profiles.yaml"),
        strict_handlers=False,
    )
    if errors:
        raise ConfigDeployError("invalid config registry: " + "; ".join(errors))
    requested = tuple(name for name in names if name)
    if requested:
        selected = []
        for name in requested:
            module = registry.find_module(modules, name)
            if module is None:
                raise ConfigDeployError(f"unknown module: {name}")
            if not registry.has_config(module):
                raise ConfigDeployError(f"module has no config declaration: {name}")
            selected.append(module)
        return selected
    return registry.filter_modules(
        modules,
        capability="config",
        os_id=registry.detect_os() if os_id is None else os_id,
    )


def audit_module(
    module: Mapping[str, Any],
    *,
    repo_root: os.PathLike[str] | str,
    home: os.PathLike[str] | str,
    state_home: os.PathLike[str] | str | None = None,
    include_absent: bool = False,
) -> ConfigModuleAudit:
    name = str(module["name"])
    repo = Path(repo_root).absolute()
    home_path = Path(home).absolute()
    try:
        declarations = declarations_from_registry(module, repo_root=repo, home=home_path)
    except (ConfigDeployError, SchemaError, OSError, ValueError) as exc:
        return ConfigModuleAudit(name, "error", "", message=str(exc))
    target = str(declarations[0][1].target)
    if not include_absent and not any(
        os.path.lexists(declaration.target) for _config_id, declaration in declarations
    ):
        return ConfigModuleAudit(name, "skipped", target)
    try:
        operations: list[ConfigOperation] = []
        statuses: set[str] = set()
        for config_id, declaration in declarations:
            strategy = declaration.strategy
            producer = (
                producer_for(name, repo_root=repo, home=home_path, config_id=config_id)
                if strategy in {"merge", "render"}
                else None
            )
            plan = compile_config_plan(
                module,
                repo_root=repo,
                home=home_path,
                state_home=state_home,
                producer=producer,
                on_takeover="skip",
                # Match config_handler's default apply policy: owned local edits are
                # backed up and overwritten; unowned divergent targets stay conflicts.
                on_conflict="backup",
                declaration=declaration,
            )
            status = plan.status
            if status != "conflict" and any(
                operation.operation == "migrate-link" for operation in plan.operations
            ):
                # Legacy symlink materialization is a separate, explicit decision;
                # routine drift apply must not silently turn links into copies.
                status = "migration"
            statuses.add(status)
            operations.extend(plan.operations)
        overall = "unchanged"
        for candidate in ("conflict", "migration", "changed"):
            if candidate in statuses:
                overall = candidate
                break
        return ConfigModuleAudit(name, overall, target, tuple(operations))
    except (ConfigDeployError, SchemaError, OSError, ValueError) as exc:
        return ConfigModuleAudit(name, "error", target, message=str(exc))


def audit_config_modules(
    *,
    repo_root: os.PathLike[str] | str,
    home: os.PathLike[str] | str,
    state_home: os.PathLike[str] | str | None = None,
    names: Iterable[str] = (),
    include_absent: bool = False,
) -> list[ConfigModuleAudit]:
    repo = Path(repo_root).absolute()
    requested = tuple(name for name in names if name)
    return [
        audit_module(
            module,
            repo_root=repo,
            home=home,
            state_home=state_home,
            include_absent=include_absent or bool(requested),
        )
        for module in _modules(repo, names=requested)
    ]


def _operation_state(operation: ConfigOperation) -> tuple[str, str] | None:
    item = operation.item
    if item.state == "conflict":
        return "conflict", item.conflict_reason or "conflict"
    if item.action == "create":
        return "missing", operation.operation
    if item.action in {"update", "chmod", "adopt"}:
        return ("mode" if operation.metadata_only else "stale"), operation.operation
    if item.action == "prune":
        return "prune", operation.operation
    if item.action in {"block", "skip"} and item.state != "unchanged":
        return item.state, item.conflict_reason or operation.operation
    return None


def audit_entries(audits: Iterable[ConfigModuleAudit]) -> Iterator[dict[str, str]]:
    """Yield one summary per included module plus one row per drift operation."""
    for audit in audits:
        if audit.status == "skipped":
            continue
        summary = {"unchanged": "ok"}.get(audit.status, audit.status)
        yield {
            "module": audit.name,
            "path": "(module)",
            "state": summary,
            "detail": audit.message,
            "target": audit.target,
        }
        for operation in audit.operations:
            mapped = _operation_state(operation)
            if mapped is None:
                continue
            state, detail = mapped
            yield {
                "module": audit.name,
                "path": operation.relative_path or ".",
                "state": state,
                "detail": detail,
                "target": operation.item.target,
            }


def clean_detail(value: str) -> str:
    return " ".join(value.replace("\t", " ").splitlines())
