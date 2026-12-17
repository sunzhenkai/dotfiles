"""进程内编排入口：直接调用 dotf_core.registry / planner / executor。

保留 modules_py / skills_map_py 辅助接口以兼容现有子命令；主执行链路
plan_and_run、detect_os、default_usage_profile 均在单进程内完成。
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from dotf_core import executor, plan_protocol, planner, registry as modules

from .errors import DotfError

SRC_DIR = Path(__file__).resolve().parent.parent  # 代码位置，不随 DOTF_REPO_ROOT 变
SCRIPTS_DIR = SRC_DIR.parent / "scripts"
REPO_ROOT = Path(os.environ.get("DOTF_REPO_ROOT", str(SRC_DIR.parent)))


class Ctx:
    """命令级全局开关（对应旧 bash 的 DOTF_* 变量）。"""

    def __init__(self) -> None:
        self.yes = False
        self.dry_run = False
        self.json = False
        self.deep = False
        self.continue_on_error = False
        self.usage_profile = ""
        self.on_conflict = ""
        self.on_takeover = ""
        self.verbose = os.environ.get("DOTF_VERBOSE", "") == "1"

    def export(self) -> None:
        """把开关写入环境，供 executor 与 handler 子进程读取。"""
        if self.deep:
            os.environ["DOTF_DEEP"] = "1"
        if self.on_conflict:
            os.environ["DOTF_ON_CONFLICT"] = self.on_conflict
        if self.on_takeover:
            os.environ["DOTF_TAKEOVER"] = self.on_takeover
        if self.verbose:
            os.environ["DOTF_VERBOSE"] = "1"


def _python(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(["python3", *map(str, args)], **kwargs)


def python_env() -> dict[str, str]:
    """以 -m 调用包内模块时保证 src/ 在子进程 PYTHONPATH 上。"""
    env = dict(os.environ)
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if str(SRC_DIR) not in parts:
        parts.insert(0, str(SRC_DIR))
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def modules_py(*args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return _python(
        "-m", "dotf_core.registry", *args,
        capture_output=capture, text=True, env=python_env(),
    )


def skills_map_py(*args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return _python(
        SRC_DIR / "agents" / "skills_map.py", *args, capture_output=capture, text=True
    )


def detect_os() -> str:
    return modules.detect_os()


def default_usage_profile() -> str:
    try:
        out = str(modules.load_profiles().get("default") or "").strip()
    except (OSError, SystemExit):
        out = ""
    return out or "full"


def plan_and_run(
    ctx: Ctx,
    actions_csv: str,
    *,
    select_all: bool = False,
    modules_csv: str = "",
    os_id: str = "",
    profile: str = "",
    config_extra: tuple[str, ...] = (),
    doctor_extra: tuple[str, ...] = (),
) -> None:
    """进程内生成并校验计划，然后直接交给 dotf_core.executor 执行。

    成功返回；失败抛 DotfError（planner → plan，执行 → handler）。
    """
    ctx.export()
    sys.stdout.flush()

    try:
        reg = modules.load_registry()
        profiles_data = modules.load_profiles()
        strict_errors = modules.validate_registry(
            reg,
            profiles_data=profiles_data,
            strict_handlers=True,
        )
    except (OSError, SystemExit) as exc:
        print(f"计划前置校验失败: {exc}", file=sys.stderr)
        raise DotfError(
            "plan",
            "计划生成失败（详见上方 planner 输出）",
            chain=["dotf_core.planner plan"],
            rc=2,
        ) from exc

    if strict_errors:
        print("计划前置 strict registry/handler 校验失败:", file=sys.stderr)
        for error in strict_errors:
            print(f"  - {error}", file=sys.stderr)
        raise DotfError(
            "plan",
            "计划生成失败（详见上方 planner 输出）",
            chain=["dotf_core.planner plan"],
            rc=1,
        )

    actions = [x.strip() for x in actions_csv.split(",") if x.strip()]
    explicit = [x.strip() for x in modules_csv.split(",") if x.strip()]
    plan = planner.build_plan(
        os_id=os_id or None,
        profile=profile or None,
        modules_explicit=explicit or None,
        actions=actions,
        select_all=select_all,
        registry=reg,
        profiles_data=profiles_data,
    )
    if plan.errors:
        print("计划校验失败:", file=sys.stderr)
        for error in plan.errors:
            print(f"  - {error}", file=sys.stderr)
        raise DotfError(
            "plan",
            "计划生成失败（详见上方 planner 输出）",
            chain=["dotf_core.planner plan"],
            rc=1,
        )

    document = plan_protocol.make_document(
        requested_os=plan.requested_os,
        detected_os=plan.detected_os,
        planned_os=plan.os_id,
        profile=plan.profile,
        requested_actions=plan.requested_actions,
        registry=plan.registry,
        ordered_modules=plan.ordered_modules,
        actions=[asdict(action) for action in plan.actions],
    )

    rc = executor.execute_plan(
        document,
        assume_yes=ctx.yes,
        dry_run=ctx.dry_run,
        json_out=ctx.json,
        continue_on_error=ctx.continue_on_error,
        config_extra=config_extra,
        doctor_extra=doctor_extra,
        repo_root=REPO_ROOT,
    )
    if rc != 0:
        raise DotfError(
            "handler",
            f"执行失败（退出码 {rc}）",
            chain=["dotf_core.executor"],
            reported=True,
            rc=rc,
        )
