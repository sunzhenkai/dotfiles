"""Production registry config dispatch through the safe plan/apply API."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import TextIO

from .config_deploy import (
    ConfigApplyResult,
    ConfigDeployError,
    ConfigPlan,
    OnConflict,
    OnTakeover,
    _load_registry_module,
    apply_config_plan,
    compile_config_plan,
    declarations_from_registry,
    deploy_config,
    takeover_targets,
)
from .config_producers import producer_for
from .schemas import SchemaError

ON_TAKEOVER_ENV = "DOTF_TAKEOVER"
ON_CONFLICT_ENV = "DOTF_ON_CONFLICT"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dotf_core.config_handler")
    parser.add_argument("module")
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--home", default=os.environ.get("HOME"))
    parser.add_argument("--state-home", default=None)
    parser.add_argument("--run-id", default=None)
    return parser


def _on_takeover_from_env(env: dict[str, str] | None = None) -> OnTakeover | None:
    """Explicit DOTF_TAKEOVER=skip|backup; unset means undecided."""
    raw = (env if env is not None else os.environ).get(ON_TAKEOVER_ENV)
    if not raw:
        return None
    policy = raw.strip().lower()
    if policy not in ("skip", "backup"):
        raise ValueError(f"unknown on-takeover policy: {raw!r} (expected skip or backup)")
    return policy  # type: ignore[return-value]


def _on_conflict_from_env(env: dict[str, str] | None = None) -> OnConflict:
    """DOTF_ON_CONFLICT=block|backup; unset means backup, same default as agents sync."""
    raw = (env if env is not None else os.environ).get(ON_CONFLICT_ENV)
    policy = (raw or "backup").strip().lower()
    if policy not in ("block", "backup"):
        raise ValueError(f"unknown on-conflict policy: {raw!r} (expected block or backup)")
    return policy  # type: ignore[return-value]


def _interactive_tty() -> tuple[TextIO, TextIO] | None:
    """Return controlling-terminal streams when the user can answer a prompt.

    The executor captures handler stdout/stderr (result parsing), so the
    prompt must go to /dev/tty; stdin still inherits the terminal. Tests and
    pipes have a non-TTY stdin, so they never touch /dev/tty.
    """
    if not sys.stdin.isatty():
        return None
    try:
        return (
            open("/dev/tty", "r", encoding="utf-8"),
            open("/dev/tty", "w", encoding="utf-8", buffering=1),
        )
    except OSError:
        return None


def _confirm_takeover(targets: list[str], *, tty_in: TextIO, tty_out: TextIO) -> bool:
    print(
        f"Takeover: {len(targets)} 个无主目标已存在且内容与受管版本不一致:",
        file=tty_out,
        flush=True,
    )
    for target in targets:
        print(f"  {target}", file=tty_out, flush=True)
    print(
        "备份原文件到 ${XDG_STATE_HOME:-~/.local/state}/dotf/backups/<run-id>/，"
        "然后写入受管内容并首次登记所有权？",
        file=tty_out,
        flush=True,
    )
    try:
        print("Takeover with backup? [y/N]: ", end="", file=tty_out, flush=True)
        answer = tty_in.readline().strip().lower()
    except (EOFError, OSError):
        return False
    return answer in {"y", "yes"}


def _decide_takeover_many(plans: list[ConfigPlan], *, compile_backups) -> OnTakeover:
    """Resolve skip/backup for one or more plans blocked by unowned divergent files.

    Explicit DOTF_TAKEOVER wins without prompting; otherwise one aggregated
    confirmation runs on the controlling TTY. Non-TTY stays fail closed.
    """
    policy = _on_takeover_from_env()
    if policy is not None:
        return policy
    if not any(plan.conflicts for plan in plans):
        return "skip"
    streams = _interactive_tty()
    if streams is None:
        return "skip"
    tty_in, tty_out = streams
    try:
        # Probe with backup to enumerate exactly which conflicts Takeover can
        # resolve; symlink/type/foreign-owner conflicts stay blocked either way.
        candidates: list[str] = []
        for backup_plan in compile_backups():
            candidates.extend(takeover_targets(backup_plan))
        if not candidates:
            return "skip"
        if _confirm_takeover(candidates, tty_in=tty_in, tty_out=tty_out):
            return "backup"
        return "skip"
    finally:
        tty_in.close()
        tty_out.close()


def decide_takeover(plan, *, compile_backup) -> OnTakeover:
    """Resolve skip/backup for a plan blocked by unowned divergent files."""
    return _decide_takeover_many([plan], compile_backups=lambda: [compile_backup()])


def _display_path(target: str, home: str) -> str:
    if home and target.startswith(home + os.sep):
        return "~" + target[len(home) :]
    return target


def _preserved_targets(plan: ConfigPlan) -> list[str]:
    """过期但被本地改过、或类型不安全的目标：保留文件，只解除托管。"""
    return [
        op.item.target
        for op in plan.operations
        if op.operation == "prune" and op.item.action == "skip"
    ]


def _drift_backup_warning(drift_backups: tuple[tuple[str, Path], ...] | list[tuple[str, Path]], home: str) -> str | None:
    # 一行汇总：handler_common.sh 只把第一条 warning 拼进结果行。
    if not drift_backups:
        return None
    pairs = "；".join(
        f"{_display_path(target, home)} → {_display_path(str(backup), home)}"
        for target, backup in drift_backups
    )
    return f"warning: 本地改动已备份后覆盖（--on-conflict=block 可改为拒绝）: {pairs}"


def run_config(
    module_name: str,
    *,
    repo_root: Path,
    home: str,
    state_home: str | None = None,
    run_id: str | None = None,
) -> tuple[str, list[str]]:
    """Run declarative config deployment in-process; returns (status, warning_lines)."""
    repo = Path(repo_root).absolute()
    module = _load_registry_module(repo, module_name)
    entries: list[tuple[Any, Any]] = []
    for config_id, declaration in declarations_from_registry(module, repo_root=repo, home=home):
        producer = (
            producer_for(module_name, repo_root=repo, home=home, config_id=config_id)
            if declaration.strategy in {"merge", "render"}
            else None
        )
        entries.append((declaration, producer))

    on_conflict = _on_conflict_from_env()

    def compile_plans(on_takeover: OnTakeover) -> list[ConfigPlan]:
        return [
            compile_config_plan(
                module,
                repo_root=repo,
                home=home,
                state_home=state_home,
                producer=producer,
                on_takeover=on_takeover,
                on_conflict=on_conflict,
                declaration=declaration,
            )
            for declaration, producer in entries
        ]

    explicit_takeover = _on_takeover_from_env()
    if explicit_takeover is not None:
        on_takeover = explicit_takeover
        plans = compile_plans(on_takeover)
    else:
        plans = compile_plans("skip")
        backup_plans_cache: list[ConfigPlan] | None = None

        def compile_backups_once() -> list[ConfigPlan]:
            nonlocal backup_plans_cache
            if backup_plans_cache is None:
                backup_plans_cache = compile_plans("backup")
            return backup_plans_cache

        on_takeover = _decide_takeover_many(
            plans, compile_backups=compile_backups_once
        )
        if on_takeover == "backup":
            plans = compile_backups_once()

    results: list[ConfigApplyResult] = []
    manifest_dirty = False
    for (declaration, producer), plan in zip(entries, plans):
        if not manifest_dirty:
            res = apply_config_plan(
                plan,
                repo_root=repo,
                home=home,
                state_home=state_home,
                run_id=run_id,
            )
            if plan.status != "unchanged":
                manifest_dirty = True
        else:
            res = deploy_config(
                module,
                repo_root=repo,
                home=home,
                state_home=state_home,
                producer=producer,
                run_id=run_id,
                on_takeover=on_takeover,
                on_conflict=on_conflict,
                declaration=declaration,
            )
        results.append(res)

    warnings: list[str] = []
    all_drift_backups = [pair for res in results for pair in res.drift_backups]
    drift_warning = _drift_backup_warning(all_drift_backups, home)
    if drift_warning:
        warnings.append(drift_warning)
    for plan in plans:
        for target in _preserved_targets(plan):
            warnings.append(
                "warning: 保留不再托管的目标（本地有改动或类型不安全，未删除）: "
                + _display_path(target, home)
            )
    status = "changed" if any(res.status == "changed" for res in results) else "unchanged"
    return status, warnings


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.home:
        raise SystemExit("HOME is required")
    try:
        status, warnings = run_config(
            args.module,
            repo_root=Path(args.repo_root),
            home=args.home,
            state_home=args.state_home,
            run_id=args.run_id,
        )
    except (ConfigDeployError, SchemaError, OSError, ValueError) as exc:
        print(f"config deploy failed: {exc}", file=sys.stderr)
        return 1
    for line in warnings:
        print(line, file=sys.stderr)
    print(status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
