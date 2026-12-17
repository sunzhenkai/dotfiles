"""dotf outdated / dotf upgrade 子命令实现。"""

from __future__ import annotations

import sys

from dotf_core import packages, term

from .errors import DotfError
from .output import emit_result
from .runner import Ctx

_HELP = ("-h", "--help")

_OUTDATED_HELP = """用法: dotf outdated [target...] [--all] [--offline] [--json] [--verbose]
  只读检查本机已装软件/工具的可用更新（自动排除 SDK/运行时/编译器）

  target...   按后端（brew/npm/standalone/tools）、模块名或包名过滤
  --all       展示全部已检查条目（含 up-to-date / unknown / pinned / excluded）
  --offline   仅本地探测（不访问网络与远端源）
  --json      输出 JSON 报告"""

_UPGRADE_HELP = """用法: dotf upgrade [target...] [--check] [--dry-run] [--yes|-y] [--all] [--offline] [--continue-on-error] [--json]
  检查并升级本机非 SDK 包与独立工具（系统包仅提示，不自动 sudo）

  target...   按后端（brew/npm/standalone/tools）、模块名或包名过滤
  --check     仅检查版本，不执行升级（等价于 dotf outdated）
  --dry-run   预览待升级项，不实际执行
  --yes, -y   跳过升级确认
  --all       检查输出包含已最新/锁定/排除条目
  --offline   仅本地探测
  --continue-on-error  单项失败后继续其余独立项
  --json      输出 JSON 报告"""


def _parse_outdated_args(argv: list[str], ctx: Ctx) -> tuple[list[str], bool, bool]:
    targets: list[str] = []
    show_all = False
    offline = False
    for arg in argv:
        if arg in _HELP:
            print(_OUTDATED_HELP)
            raise SystemExit(0)
        if arg == "--all":
            show_all = True
        elif arg == "--offline":
            offline = True
        elif arg == "--json":
            ctx.json = True
        elif arg == "--verbose":
            ctx.verbose = True
        elif arg.startswith("-"):
            raise DotfError("usage", f"错误: outdated 未知选项 '{arg}'")
        else:
            targets.append(arg)
    return targets, show_all, offline


def _parse_upgrade_args(argv: list[str], ctx: Ctx) -> tuple[list[str], bool, bool, bool]:
    targets: list[str] = []
    check_only = False
    show_all = False
    offline = False
    for arg in argv:
        if arg in _HELP:
            print(_UPGRADE_HELP)
            raise SystemExit(0)
        if arg == "--check":
            check_only = True
        elif arg == "--dry-run":
            ctx.dry_run = True
        elif arg in ("--yes", "-y"):
            ctx.yes = True
        elif arg == "--all":
            show_all = True
        elif arg == "--offline":
            offline = True
        elif arg == "--continue-on-error":
            ctx.continue_on_error = True
        elif arg == "--json":
            ctx.json = True
        elif arg == "--verbose":
            ctx.verbose = True
        elif arg.startswith("-"):
            raise DotfError("usage", f"错误: upgrade 未知选项 '{arg}'")
        else:
            targets.append(arg)
    return targets, check_only, show_all, offline


def _format_backends_header(report: packages.CheckReport) -> str:
    active = [b.name for b in report.backends if b.available]
    missing = [b.name for b in report.backends if not b.available]
    parts = [
        term.paint("▸", "accent"),
        term.paint(f"版本检查 · OS={report.os_id}", "bold"),
        f"已检测到: {', '.join(active) if active else '无'}",
    ]
    if missing:
        parts.append(term.paint(f"未安装: {', '.join(missing)}", "dim"))
    return " · ".join([parts[0] + " " + parts[1], *parts[2:]])


def _status_badge(status: str) -> str:
    if status == "outdated":
        return term.paint("outdated", "warn")
    if status == "self-update":
        return term.paint("self-update", "accent")
    if status == "up-to-date":
        return term.paint("up-to-date", "ok")
    if status == "unknown":
        return term.paint("unknown", "warn")
    if status == "system-managed":
        return term.paint("system-managed", "dim")
    if status == "pinned":
        return term.paint("pinned", "dim")
    if status == "excluded":
        return term.paint("excluded", "dim")
    if status == "error":
        return term.paint("error", "err")
    return status


def _render_check_human(
    report: packages.CheckReport,
    items: list[packages.PackageItem],
    unmatched: list[str],
    *,
    show_all: bool,
    explicit_targets: list[str],
) -> None:
    print(_format_backends_header(report))

    if unmatched:
        print(term.paint(f"! 本机未检测到目标: {', '.join(unmatched)}", "warn"))

    if show_all or explicit_targets:
        visible = list(items)
    else:
        visible = [
            item
            for item in items
            if item.status in ("outdated", "self-update", "error", "unknown")
            or (item.status == "system-managed" and bool(item.latest))
        ]

    rows: list[tuple[str, str, str, str, str]] = []
    for item in visible:
        cur = item.current or "?"
        lat = item.latest or ("-" if item.status == "self-update" else "?")
        if item.status == "system-managed" and item.provenance:
            lat = f"{lat} ({item.provenance})" if item.latest else item.provenance
        rows.append((item.name, item.backend, cur, lat, _status_badge(item.status)))

    if show_all and report.excluded and not explicit_targets:
        for ex in report.excluded:
            rows.append((ex.name, ex.backend, "-", "-", _status_badge("excluded")))

    if rows:
        print()
        for line in term.table(("PACKAGE", "BACKEND", "CURRENT", "LATEST", "STATUS"), rows):
            print(line)
    else:
        print()
        print(term.paint("✓ 未发现需要更新的条目", "ok"))

    sys_hints = [
        item
        for item in items
        if item.status == "system-managed" and item.upgrade_hint and (item.latest or explicit_targets or show_all)
    ]
    if sys_hints:
        print()
        print(term.paint("系统包管理器托管（不自动 sudo 升级，可按需手动执行）:", "dim"))
        for item in sys_hints:
            ver_info = f" ({item.current or '?'} -> {item.latest})" if item.latest else ""
            print(f"  {item.name}{ver_info}: {item.upgrade_hint}")

    unknown_hints = [item for item in items if item.status == "unknown" and item.path]
    if unknown_hints:
        print()
        print(term.paint("当前版本无法确认（PATH 实际命中以下二进制，请手动核对）:", "dim"))
        for item in unknown_hints:
            print(f"  {item.name}: {item.path}")

    s = report.summary()
    summary_bits = [
        f"已检查 {s['total']} 项",
        f"可更新 {s['outdated']} 项",
        f"自查更新 {s['self_update']} 项",
    ]
    if s["unknown"]:
        summary_bits.append(f"未知 {s['unknown']} 项")
    summary_bits.extend(
        [
            f"已最新 {s['up_to_date']} 项",
            f"系统托管 {s['system_managed']} 项",
            f"已排除 SDK {s['excluded']} 项",
        ]
    )
    print()
    print(" · ".join(summary_bits))


def _render_upgrade_results_human(upgrade_report: packages.UpgradeReport) -> None:
    if not upgrade_report.results:
        print(term.paint("✓ 没有需要升级的条目", "ok"))
        return

    rows: list[tuple[str, str, str, str, str, str]] = []
    for res in upgrade_report.results:
        if res.status == "upgraded":
            badge = term.paint("upgraded", "ok")
        elif res.status == "failed":
            badge = term.paint("failed", "err")
        elif res.status == "skipped":
            badge = term.paint("skipped", "dim")
        else:
            badge = res.status
        rows.append(
            (
                res.name,
                res.backend,
                res.before or "?",
                res.after or "-",
                badge,
                res.message,
            )
        )

    print()
    for line in term.table(("PACKAGE", "BACKEND", "BEFORE", "AFTER", "RESULT", "DETAIL"), rows):
        print(line)

    s = upgrade_report.summary()
    prefix = "预览" if upgrade_report.dry_run else "完成"
    print()
    print(
        f"{prefix}: 总计 {s['total']} 项 · 升级 {s['upgraded']} · "
        f"跳过 {s['skipped']} · 失败 {s['failed']}"
    )


def cmd_outdated(ctx: Ctx, argv: list[str]) -> int:
    try:
        targets, show_all, offline = _parse_outdated_args(argv, ctx)
    except SystemExit:
        return 0

    try:
        report = packages.check_packages(targets=targets or None, offline=offline)
        matched, unmatched = packages.validate_and_filter_targets(report, targets or None)
    except packages.ExcludedTargetError as exc:
        raise DotfError("usage", str(exc)) from exc

    if ctx.json:
        payload = report.to_dict()
        if targets:
            payload["items"] = [item.to_dict() for item in matched]
            payload["unmatched"] = unmatched
        emit_result("outdated", payload, json_mode=True)
        return 0

    _render_check_human(
        report,
        matched,
        unmatched,
        show_all=show_all,
        explicit_targets=targets,
    )
    return 0


def cmd_upgrade(ctx: Ctx, argv: list[str]) -> int:
    try:
        targets, check_only, show_all, offline = _parse_upgrade_args(argv, ctx)
    except SystemExit:
        return 0

    try:
        report = packages.check_packages(targets=targets or None, offline=offline)
        matched, unmatched = packages.validate_and_filter_targets(report, targets or None)
    except packages.ExcludedTargetError as exc:
        raise DotfError("usage", str(exc)) from exc

    if check_only:
        if ctx.json:
            payload = report.to_dict()
            payload["check_only"] = True
            if targets:
                payload["items"] = [item.to_dict() for item in matched]
                payload["unmatched"] = unmatched
            emit_result("upgrade", payload, json_mode=True)
            return 0
        _render_check_human(
            report,
            matched,
            unmatched,
            show_all=show_all,
            explicit_targets=targets,
        )
        return 0

    upgradable = [
        item for item in matched if item.upgradable and item.status in ("outdated", "self-update")
    ]

    if not upgradable:
        empty_report = packages.UpgradeReport(check=report, results=[], dry_run=ctx.dry_run)
        if ctx.json:
            payload = empty_report.to_dict()
            if unmatched:
                payload["unmatched"] = unmatched
            emit_result("upgrade", payload, json_mode=True)
            return 0
        _render_check_human(
            report,
            matched,
            unmatched,
            show_all=show_all,
            explicit_targets=targets,
        )
        return 0

    if not ctx.dry_run and not ctx.yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise DotfError("env", "错误: 非 TTY 环境请使用 --yes 或 --dry-run")
        _render_check_human(
            report,
            upgradable,
            unmatched,
            show_all=True,
            explicit_targets=targets,
        )
        try:
            answer = input(f"\n确认升级以上 {len(upgradable)} 项? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            print("已取消")
            return 0
        if answer not in ("y", "yes"):
            print("已取消")
            return 0

    upgrade_report = packages.run_upgrades(
        report, matched, dry_run=ctx.dry_run, continue_on_error=ctx.continue_on_error
    )
    failed = [res for res in upgrade_report.results if res.status == "failed"]

    if ctx.json:
        if failed:
            raise DotfError(
                "handler",
                f"升级失败: {', '.join(r.name for r in failed)}",
                rc=4,
            )
        payload = upgrade_report.to_dict()
        if unmatched:
            payload["unmatched"] = unmatched
        emit_result("upgrade", payload, json_mode=True)
        return 0

    print(_format_backends_header(report))
    if unmatched:
        print(term.paint(f"! 本机未检测到目标: {', '.join(unmatched)}", "warn"))
    _render_upgrade_results_human(upgrade_report)

    if failed:
        raise DotfError(
            "handler",
            f"升级完成，{len(failed)} 项失败",
            rc=4,
            reported=True,
        )
    return 0
