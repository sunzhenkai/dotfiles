"""独立子命令：path / status / tui / retry / init / pull / update。

每个函数对应旧 bin/dotf 的一个 cmd_*，文案与分支逐一对齐。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from dotf_core import term

from .errors import DotfError
from .help_text import HELP_TEXT
from .upgrade_cmd import cmd_outdated, cmd_upgrade  # noqa: F401
from .runner import (
    Ctx,
    REPO_ROOT,
    SCRIPTS_DIR,
    SRC_DIR,
    default_usage_profile,
    detect_os,
    modules_py,
    plan_and_run,
    python_env,
)

HELP = "-h", "--help"


def cmd_path() -> int:
    print(REPO_ROOT)
    return 0


def cmd_status(ctx: Ctx, argv: list[str]) -> int:
    usage_profile = ""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--profile":
            i += 1
            if i >= len(argv):
                raise DotfError("usage", "错误: --profile 需要参数")
            usage_profile = argv[i]
        elif arg == "--json":
            ctx.json = True
        elif arg in HELP:
            print("用法: dotf status [--profile <name>] [--json]")
            print("  只读 L0 检查；不安装、不改配置、不跑 L1")
            return 0
        else:
            raise DotfError("usage", f"错误: 未知选项 {arg}")
        i += 1

    if not usage_profile:
        usage_profile = default_usage_profile()

    os.environ["DOTF_STATUS_MODE"] = "1"
    os.environ["DOTF_YES"] = "1"
    ctx.yes = True
    ctx.continue_on_error = True

    header = (
        term.paint("▸", "accent")
        + " "
        + term.paint(f"环境状态 · profile={usage_profile}", "bold")
        + term.paint("（只读 L0）", "dim")
    )
    print(header, file=sys.stderr if ctx.json else sys.stdout)
    plan_and_run(ctx, "doctor", profile=usage_profile)
    return 0


_CONFIG_USAGE = """用法: dotf config [--check|--apply] [选项...]

对已部署的模块配置做声明式对账（复用 config plan，只读检查不写文件）。
默认只检查目标已存在的模块，避免给未使用的模块凭空生成配置。

  --check             只读对账（默认）；漂移是会话数据，不是命令失败
  --apply             只对 drift 模块执行 config；conflict/error 模块跳过并报非零
  --migrate-links     apply 时也处理旧软链 → 当前 copy 策略的迁移项（默认跳过）
  --on-conflict MODE  apply 时处理冲突模块策略（block|backup；backup 时纳入冲突模块）
  --takeover MODE     apply 时接管无主文件策略（skip|backup；backup 时纳入冲突模块）
  --modules a,b       只检查指定模块（可重复；显式模块即使目标不存在也检查）
  --all               同时报告目标不存在的模块（默认跳过）
  --format FORMAT     table（默认）/ tsv / json；tsv 行首为 CONFIGDRIFT
  --json              等价 --format json
  --yes, -y           apply 时非交互确认；也可放在 config 前作为全局参数
  --dry-run           apply 只生成执行计划，不写配置
"""


def cmd_config(ctx: Ctx, argv: list[str]) -> int:
    apply_mode = False
    include_absent = False
    migrate_links = False
    names: list[str] = []
    fmt = "json" if ctx.json else "table"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in HELP:
            print(_CONFIG_USAGE)
            return 0
        if arg == "--check":
            apply_mode = False
        elif arg == "--apply":
            apply_mode = True
        elif arg == "--all":
            include_absent = True
        elif arg == "--migrate-links":
            migrate_links = True
        elif arg in ("--yes", "-y"):
            ctx.yes = True
        elif arg == "--dry-run":
            ctx.dry_run = True
        elif arg == "--json":
            fmt = "json"
        elif arg == "--on-conflict" or arg.startswith("--on-conflict="):
            if arg == "--on-conflict":
                i += 1
                if i >= len(argv):
                    raise DotfError("usage", "错误: --on-conflict 需要参数（block|backup）")
                value = argv[i]
            else:
                value = arg.split("=", 1)[1]
            if value not in ("block", "backup"):
                raise DotfError("usage", "错误: --on-conflict 只接受 block 或 backup")
            ctx.on_conflict = value
        elif arg == "--takeover" or arg.startswith("--takeover="):
            if arg == "--takeover":
                i += 1
                if i >= len(argv):
                    raise DotfError("usage", "错误: --takeover 需要参数（skip|backup）")
                value = argv[i]
            else:
                value = arg.split("=", 1)[1]
            if value not in ("skip", "backup"):
                raise DotfError("usage", "错误: --takeover 只接受 skip 或 backup")
            ctx.on_takeover = value
        elif arg in ("--modules", "--format"):
            i += 1
            if i >= len(argv):
                raise DotfError("usage", f"错误: {arg} 需要参数")
            if arg == "--modules":
                names.extend(x.strip() for x in argv[i].split(",") if x.strip())
            else:
                fmt = argv[i]
        else:
            raise DotfError("usage", f"错误: config 不接受参数 '{arg}'\n{_CONFIG_USAGE}")
        i += 1
    if fmt not in {"table", "tsv", "json"}:
        raise DotfError("usage", f"错误: 未知输出格式 '{fmt}'（table/tsv/json）")

    from dotf_core.config_audit import (
        audit_config_modules,
        audit_entries,
        clean_detail,
    )
    from dotf_core.config_deploy import ConfigDeployError
    from dotf_core.schemas import SchemaError

    try:
        audits = audit_config_modules(
            repo_root=REPO_ROOT,
            home=os.environ.get("HOME", str(Path.home())),
            names=names,
            include_absent=include_absent,
        )
    except (ConfigDeployError, SchemaError, OSError, ValueError) as exc:
        raise DotfError("env", f"配置对账初始化失败: {exc}") from exc
    entries = list(audit_entries(audits))

    if fmt == "tsv":
        for entry in entries:
            print("\t".join((
                "CONFIGDRIFT",
                entry["module"],
                entry["path"],
                entry["state"],
                clean_detail(entry["detail"]),
            )))
    elif fmt == "json":
        print(json.dumps({"ok": not any(a.status == "error" for a in audits),
                          "modules": entries}, ensure_ascii=False, indent=2))
    else:
        included = [a for a in audits if a.status != "skipped"]
        skipped = len(audits) - len(included)
        drifted = [a for a in included if a.status != "unchanged"]
        print(
            f"模块配置对账 · 检查 {len(included)} 个 · 待同步 {len(drifted)} 个 · "
            f"跳过 {skipped} 个（目标不存在）"
        )
        by_module = {name: [e for e in entries if e["module"] == name]
                     for name in {a.name for a in included}}
        home = str(Path.home())
        icons = {"unchanged": "✓", "changed": "~", "migration": "→",
                 "conflict": "!", "error": "✗"}
        for audit in included:
            target = audit.target
            if target.startswith(home + os.sep):
                target = "~" + target[len(home):]
            print(f"{icons.get(audit.status, '?')} {audit.name:<14} {audit.status:<10} {target}")
            for entry in by_module.get(audit.name, []):
                if entry["path"] == "(module)":
                    if entry["detail"]:
                        print(f"    {clean_detail(entry['detail'])}")
                    continue
                print(f"    {entry['state']:<10} {entry['path']}  {clean_detail(entry['detail'])}")

    errors = [a for a in audits if a.status == "error"]
    if not apply_mode:
        return 1 if errors else 0

    conflicts = [a.name for a in audits if a.status == "conflict"]
    migrations = [a.name for a in audits if a.status == "migration"]
    apply_conflicts = ctx.on_conflict == "backup" or ctx.on_takeover == "backup"
    if errors:
        print("跳过对账失败模块: " + "; ".join(f"{a.name}: {a.message}" for a in errors))
    if conflicts and not apply_conflicts:
        print("跳过冲突模块（需人工处理）: " + ", ".join(conflicts))
    if migrations and not migrate_links:
        print("跳过旧软链迁移模块（--migrate-links 才处理）: " + ", ".join(migrations))
    changed = [a.name for a in audits if a.status == "changed"]
    if migrate_links:
        changed.extend(migrations)
    if apply_conflicts:
        changed.extend(conflicts)
    skipped = bool(errors or (conflicts and not apply_conflicts) or (migrations and not migrate_links))
    if not changed:
        print("✓ 没有可应用的模块配置漂移")
        return 1 if skipped else 0
    print("将对漂移模块执行 config: " + ", ".join(changed))
    plan_and_run(ctx, "config", modules_csv=",".join(changed))
    return 1 if skipped else 0


def cmd_overlay(ctx: Ctx, argv: list[str]) -> int:
    if not argv or argv[0] in HELP:
        print("用法: dotf overlay lint [--fix]")
        return 0
    sub = argv[0]
    if sub != "lint":
        raise DotfError("usage", f"错误: overlay 不支持子命令 '{sub}'（仅支持 lint）")
    fix = False
    for arg in argv[1:]:
        if arg in HELP:
            print("用法: dotf overlay lint [--fix]")
            return 0
        if arg == "--fix":
            fix = True
        else:
            raise DotfError("usage", f"错误: overlay lint 不接受参数 '{arg}'")

    from dotf_core.overlays import OverlayError, lint_overlays

    try:
        issues, fixed_files = lint_overlays(
            REPO_ROOT,
            home=Path(os.environ.get("HOME", str(Path.home()))),
            fix=fix,
        )
    except (OSError, OverlayError, ValueError) as exc:
        raise DotfError("env", f"overlay 检查失败: {exc}") from exc

    if not issues:
        print("✓ overlay 检查通过，无问题")
        return 0
    for issue in issues:
        print(f"! {issue}")
    if fix:
        print(f"✓ 已自动修复 {len(fixed_files)} 个 overlay 文件（已生成 .bak-* 备份）")
        return 0
    return 1


def cmd_tui(ctx: Ctx, argv: list[str]) -> int:
    for arg in argv:
        if arg in HELP:
            print("用法: dotf tui")
            print("  需要 TTY；缺 Textual 时失败并提示用户级安装")
            print("  提交后走与 CLI 相同的计划确认（/dev/tty）")
            return 0
        if arg in (
            "-i", "-c", "-d", "--install", "--config", "--doctor",
            "--uninstall", "--deconfig", "-ic", "-id", "-cd", "-icd", "-a", "--all",
        ):
            raise DotfError(
                "usage",
                "错误: tui 为独立命令，不能与动作旗标混用\n"
                "请改用 CLI，例如: dotf nvim --deconfig 或 dotf agents -c",
            )
        raise DotfError(
            "usage",
            f"错误: tui 不接受参数 '{arg}'\n请改用 CLI 动词",
        )

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "错误: dotf tui 需要 TTY。请改用 CLI，例如: dotf nvim --deconfig 或 dotf agents -c",
            file=sys.stderr,
        )
        return 2
    os.execvp(
        sys.executable,
        [sys.executable, "-m", "dotf_tui"],
    )
    return 0  # pragma: no cover - execvp 不返回


def cmd_retry(ctx: Ctx) -> int:
    from dotf_core import executor, retry_plan

    try:
        document, count = retry_plan.build_retry_document()
    except retry_plan.RetryPlanError as exc:
        print(str(exc), file=sys.stderr)
        raise DotfError(
            "plan" if exc.rc == 1 else "env",
            "无法从报告中重建失败计划",
            reported=True,
            rc=exc.rc,
        ) from exc

    print(f"将重试 {count} 个失败动作")
    sys.stdout.flush()
    rc = executor.execute_plan(
        document,
        assume_yes=True,
        json_out=ctx.json,
        continue_on_error=ctx.continue_on_error,
        repo_root=REPO_ROOT,
    )
    if rc != 0:
        raise DotfError("handler", f"重试执行失败（退出码 {rc}）", reported=True, rc=rc)
    return 0


# ============================================================
# init
# ============================================================

_INIT_HELP = """用法: dotf init [--os <id>] [--profile <name>] [--yes] [--dry-run] [--continue-on-error] [--list]

  OS 决定平台适用性；--profile 选择使用场景（默认 full）
  --os <id>        强制 OS（darwin、ubuntu、arch…）
  --profile <name> 使用场景 profile（minimal/remote/desktop/full）
  --list           列出 OS 与使用场景 profile
  --dry-run        只展示计划（允许跨 OS 预览）
  --continue-on-error 失败后仅继续依赖无关动作（最终仍非零）
  --yes            跳过计划确认与副作用确认"""


def cmd_init(ctx: Ctx, argv: list[str]) -> int:
    force_os = ""
    list_only = False
    usage_profile = ""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--list":
            list_only = True
        elif arg == "--os":
            i += 1
            if i >= len(argv):
                raise DotfError("usage", "错误: --os 需要参数")
            force_os = argv[i]
        elif arg == "--profile":
            i += 1
            if i >= len(argv):
                raise DotfError("usage", "错误: --profile 需要参数")
            usage_profile = argv[i]
        elif arg in ("--yes", "-y"):
            ctx.yes = True
        elif arg == "--dry-run":
            ctx.dry_run = True
        elif arg == "--continue-on-error":
            ctx.continue_on_error = True
        elif arg in HELP:
            print(_INIT_HELP)
            return 0
        else:
            print(f"错误: 未知 init 选项 '{arg}'")
            print("用法: dotf init [--os <id>] [--profile <name>] [--list]")
            return 1
        i += 1

    if list_only:
        print("可用 OS profile:")
        proc = modules_py("profiles", "os", capture=True)
        for line in proc.stdout.splitlines():
            print(f"  {line}")
        print()
        print("可用使用场景 profile:")
        proc = modules_py("profiles", "usage", capture=True)
        for line in proc.stdout.splitlines():
            print(f"  {line}")
        return 0

    if not usage_profile:
        usage_profile = default_usage_profile()

    if force_os:
        os_id = force_os
        print(f"使用强制 OS: {os_id}")
    else:
        os_id = detect_os()
        print(f"检测到 OS: {os_id}")

    print("============================================")
    print(f"  Dotfiles 初始化 (os={os_id} profile={usage_profile})")
    print("============================================")
    print()

    plan_and_run(ctx, "install,config", os_id=os_id, profile=usage_profile)
    return 0


# ============================================================
# pull
# ============================================================

def _git(*args: str) -> subprocess.CompletedProcess:
    sys.stdout.flush()  # 子进程直写 fd，先冲刷 Python 缓冲保证输出顺序
    return subprocess.run(["git", *args], cwd=REPO_ROOT)


def _head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True
    ).stdout.strip()


def _stash_ref() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", "refs/stash"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _protective_pull() -> str:
    """stash → pull → pop。返回拉取前的 HEAD（用于比对是否有新提交）。"""
    def dirty() -> bool:
        return (
            _git("diff", "--quiet").returncode != 0
            or _git("diff", "--cached", "--quiet").returncode != 0
            or bool(
                subprocess.run(
                    ["git", "ls-files", "--others", "--exclude-standard"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
            )
        )

    before = _head()
    stashed = False
    if dirty():
        print("检测到未提交的改动，执行 stash...")
        stash_before = _stash_ref()
        if _git("stash", "push", "-u", "-m", "dotf-pull-auto").returncode != 0:
            raise DotfError("env", "错误: git stash 失败")
        stashed = _stash_ref() != stash_before

    print("拉取最新代码...")
    if _git("pull").returncode != 0:
        print("错误: git pull 失败")
        if stashed:
            print("改动已 stash，请手动恢复: git stash pop")
        raise DotfError("env", "错误: git pull 失败")

    if stashed:
        print("恢复暂存的改动...")
        if _git("stash", "pop").returncode != 0:
            print()
            print("⚠️  stash pop 发生冲突，请手动解决：")
            print("   1. 查看冲突文件: git status")
            print("   2. 解决冲突后: git stash drop")
            raise DotfError("conflict", "stash pop 冲突，请手动解决")
    return before


def cmd_pull() -> int:
    _protective_pull()
    print("✓ dotfiles 已更新")
    return 0


_UPDATE_NEXT_STEPS = (
    ("dotf agents -c", "同步全局指令、Antigravity 桥接与 OpenSpec skills"),
    ("dotf config --apply", "只重新配置有漂移的已部署模块"),
    ("dotf -c -a", "重新配置全部模块（当前 OS，不论是否有漂移）"),
    ("dotf status", "只读检查环境状态"),
)


def cmd_update() -> int:
    before = _protective_pull()
    after = _head()
    if before == after:
        print("✓ dotfiles 已是最新，无需后续操作")
        return 0
    print("✓ dotfiles 已更新")

    log = subprocess.run(
        ["git", "log", "--oneline", f"{before}..{after}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    commits = [line for line in log.stdout.splitlines() if line.strip()]
    if commits:
        print()
        print(f"本次拉入 {len(commits)} 个提交:")
        for line in commits[:10]:
            print(f"  {line}")
        if len(commits) > 10:
            print(f"  ... 其余 {len(commits) - 10} 个略")

    print()
    print("下一步（按需同步到本机）:")
    width = max(len(cmd) for cmd, _ in _UPDATE_NEXT_STEPS)
    for cmd, desc in _UPDATE_NEXT_STEPS:
        print(f"  {cmd:<{width}}  # {desc}")
    return 0
