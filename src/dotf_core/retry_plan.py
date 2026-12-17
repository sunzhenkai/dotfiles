#!/usr/bin/env python3
"""Select failed candidates from a complete summary and invoke the normal planner."""

from __future__ import annotations

import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotf_core import execution_state  # noqa: E402
from dotf_core import plan_protocol  # noqa: E402
from dotf_core import planner  # noqa: E402
from dotf_core import registry as modules  # noqa: E402
from dotf_core.sanitize import sanitize_for_terminal  # noqa: E402


class RetryPlanError(RuntimeError):
    def __init__(self, message: str, rc: int = 1) -> None:
        super().__init__(message)
        self.rc = rc


def build_retry_document(report_path: Path | None = None) -> tuple[dict[str, Any], int]:
    """Build and validate a retry plan document directly from the latest summary."""
    try:
        summary = execution_state.load_latest_summary(report_path)
    except execution_state.StateError as exc:
        raise RetryPlanError(f"错误: 最近执行报告不可用: {sanitize_for_terminal(str(exc))}", rc=2) from exc

    failed = [action for action in summary["actions"] if action["status"] == "failed"]
    if not failed:
        raise RetryPlanError("错误: 最近执行报告中没有 failed 动作", rc=1)

    candidates = [
        {
            "module": action["module"],
            "action": action["action"],
            "dependency_hash": action["dependency_hash"],
        }
        for action in failed
    ]
    candidate_pairs = {(item["module"], item["action"]) for item in candidates}
    if len(candidate_pairs) != len(candidates):
        raise RetryPlanError("错误: 最近执行报告包含重复 failed 动作", rc=1)

    try:
        registry = modules.load_registry()
        profiles_data = modules.load_profiles()
        strict_errors = modules.validate_registry(
            registry, profiles_data=profiles_data, strict_handlers=True
        )
    except (OSError, SystemExit) as exc:
        raise RetryPlanError(f"计划前置校验失败: {exc}", rc=2) from exc
    if strict_errors:
        lines = ["计划前置 strict registry/handler 校验失败:"] + [
            f"  - {error}" for error in strict_errors
        ]
        lines.append("建议: 重新运行正常计划（如 dotf init / 指定模块）")
        raise RetryPlanError("\n".join(lines), rc=1)

    plan = planner.build_retry_plan(
        candidates,
        os_id=summary["os"],
        profile=summary["profile"],
        registry=registry,
        profiles_data=profiles_data,
    )
    if plan.errors:
        lines = ["计划校验失败:"] + [f"  - {error}" for error in plan.errors]
        lines.append("建议: 重新运行正常计划（如 dotf init / 指定模块）")
        raise RetryPlanError("\n".join(lines), rc=1)

    try:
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
        document = plan_protocol.validate(document)
    except (OSError, plan_protocol.ProtocolError, ValueError) as exc:
        raise RetryPlanError(f"错误: retry 计划生成失败: {sanitize_for_terminal(str(exc))}", rc=2) from exc

    actual_pairs = {(item["module"], item["action"]) for item in document["actions"]}
    if actual_pairs != candidate_pairs or len(document["actions"]) != len(candidates):
        raise RetryPlanError("错误: retry planner 产生了候选之外的新动作", rc=2)

    return document, len(candidates)


def main() -> int:
    if len(sys.argv) != 3:
        print("用法: retry_plan.py <report.json> <out-plan>", file=sys.stderr)
        return 2
    report_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    try:
        document, count = build_retry_document(report_path)
        temporary = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        temporary.write_text(plan_protocol.dumps(document), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, out_path)
        os.chmod(out_path, 0o600)
    except RetryPlanError as exc:
        print(str(exc), file=sys.stderr)
        return exc.rc
    except OSError as exc:
        print(f"错误: retry 计划生成失败: {sanitize_for_terminal(str(exc))}", file=sys.stderr)
        return 2

    print(f"将重试 {count} 个失败动作")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
