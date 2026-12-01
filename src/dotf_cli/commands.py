"""独立子命令：path / status / tui / retry / skills / agents / init / pull。

每个函数对应旧 bin/dotf 的一个 cmd_*，文案与分支逐一对齐。
"""

from __future__ import annotations

import json
import os
import shutil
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
    skills_map_py,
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
                "请改用 CLI，例如: dotf nvim --deconfig 或 dotf agents skill apply <id>",
            )
        raise DotfError(
            "usage",
            f"错误: tui 不接受参数 '{arg}'\n请改用 CLI 动词",
        )

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "错误: dotf tui 需要 TTY。请改用 CLI，例如: dotf nvim --deconfig 或 dotf agents skill apply <id>",
            file=sys.stderr,
        )
        return 2
    os.execvp(
        sys.executable,
        [sys.executable, "-m", "dotf_tui"],
    )
    return 0  # pragma: no cover - execvp 不返回


def cmd_retry(ctx: Ctx) -> int:
    report = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; dotf_report_load',
            "_",
            str(SCRIPTS_DIR / "lib" / "report.sh"),
        ],
        capture_output=True,
        text=True,
    )
    if report.returncode != 0:
        sys.stderr.write(report.stderr)
        raise DotfError("env", "无法加载最近执行报告")

    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write(report.stdout)
        report_file = f.name
    with tempfile.NamedTemporaryFile(mode="w", suffix=".plan", delete=False) as f:
        plan_file = f.name
    try:
        proc = subprocess.run(
            ["python3", "-m", "dotf_core.retry_plan", report_file, plan_file],
            env=python_env(),
        )
        if proc.returncode != 0:
            raise DotfError("plan", "无法从报告中重建失败计划")
        os.environ["DOTF_YES"] = "1"
        rc = subprocess.run(
            ["bash", str(SCRIPTS_DIR / "run_plan.sh"), "--yes", "--plan-file", plan_file]
        ).returncode
        if rc != 0:
            raise DotfError("handler", f"重试执行失败（退出码 {rc}）", reported=True, rc=rc)
    finally:
        os.unlink(report_file)
        os.unlink(plan_file)
    return 0


# ============================================================
# skills
# ============================================================

_SKILLS_HELP = """用法: dotf skills -c|--config [选项...]
      dotf skills list
      dotf skills add <package> [--global|--project] [选项...]
      dotf skills -i <package> [选项...]
      dotf skills -r|--uninstall [skill-name] [选项...]
  -c 安装编目 Desired Set 的全部 skill（一手 + 锁定第三方 + OpenSpec CLI）
     不含全局 AGENTS.md；完整 agent 运行时仍用 dotf agents -c
  list 列出编目已知 skill（按 group，标注 optional 与 alias）
  add 通过 npx skills 安装；未指定范围时交互选择用户级或项目级
  -i 通过 npx skills 安装；<package> 一般直接写 skill 名称（兼容语法）
  -r 移除已安装 skill；省略名称时进入 npx skills 交互式移除
  <name> 解析顺序：先匹配 agents/skills.yaml 的 group，再匹配 skill id 或 alias，
  最后按字面透传给 npx skills 搜索；一手 skill 请用 dotf agents skill apply
  也可写 owner/repo 或 URL 来指定来源仓库
  默认交互式：npx skills 会询问安装位置与目标 agents
  -g 全局；--project 当前项目；-y 跳过询问；-a 指定 agents
示例:
  dotf skills -c --dry-run
  dotf skills -c --yes
  dotf skills add senv-cli
  dotf skills add senv-cli --global
  dotf skills add senv-cli --project
  dotf skills -i frontend-design
  dotf skills -i frontend-design --project
  dotf skills -r design-taste-frontend"""


def _install_all_catalog_skills(ctx: Ctx, argv: list[str]) -> int:
    """Sync first-party + locked third-party + OpenSpec skills to all layouts."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in HELP:
            print(_SKILLS_HELP)
            return 0
        if arg in ("--yes", "-y"):
            ctx.yes = True
        elif arg == "--dry-run":
            ctx.dry_run = True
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
        elif arg == "--verbose":
            ctx.verbose = True
        elif arg.startswith("-"):
            raise DotfError(
                "usage",
                f"错误: skills -c 不接受 '{arg}'（npx 选项请用 -i/-r）",
            )
        else:
            raise DotfError("usage", f"错误: skills -c 不接受额外参数 '{arg}'")
        i += 1

    if not ctx.dry_run and not ctx.yes and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DotfError("env", "错误: 非 TTY 环境请使用 --yes 或 --dry-run")

    ctx.export()
    print("==> skills -c  安装编目全部 skill", flush=True)
    agents_dir = str(SRC_DIR / "agents")
    if agents_dir not in sys.path:
        sys.path.insert(0, agents_dir)
    import sync_all  # noqa: E402

    results = sync_all.run_sync(
        REPO_ROOT,
        skills_only=True,
        dry_run=ctx.dry_run,
        on_conflict=ctx.on_conflict or None,  # type: ignore[arg-type]
        on_takeover=ctx.on_takeover or None,  # type: ignore[arg-type]
        verbose=ctx.verbose,
    )
    failed_rc, summary, _details = sync_all.format_failure_summary(results)
    if failed_rc:
        raise DotfError("handler", summary)
    print("✓ skills 全量安装完成")
    return 0


def _select_skill_scope() -> str:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DotfError(
            "env",
            "dotf skills add 未指定安装范围；请使用 --global 或 --project",
        )

    print("请选择 skill 安装范围:")
    print("  1) 用户级（全局）")
    print("  2) 项目级（当前项目）")
    print("输入 1 或 2，q 取消")
    while True:
        try:
            choice = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            raise DotfError("usage", "已取消")
        if choice in ("1", "用户级", "全局"):
            return "-g"
        if choice in ("2", "项目级", "项目"):
            return ""
        if choice in ("q", "Q"):
            raise DotfError("usage", "已取消")
        print("无效选择，请输入 1 或 2")


def _list_catalog_skills(argv: list[str]) -> int:
    for arg in argv:
        if arg in HELP:
            print(_SKILLS_HELP)
            return 0
        raise DotfError("usage", f"错误: skills list 不接受 '{arg}'")
    proc = skills_map_py("--list", capture=True)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return 1
    sys.stdout.write(proc.stdout)
    return 0


def cmd_skills(ctx: Ctx, argv: list[str]) -> int:
    if not argv:
        print("错误: 需要 -c/--config、list、add、-i/--install 或 -r/--remove 动作")
        print("用法: dotf skills -c|--config")
        print("      dotf skills list")
        print("      dotf skills add <package> [--global|--project] [选项...]")
        print("      dotf skills -i <package> [选项...]")
        return 1
    verb = argv[0]
    mode = "add"
    interactive_scope = False
    if verb in ("-c", "--config"):
        return _install_all_catalog_skills(ctx, argv[1:])
    if verb == "list":
        return _list_catalog_skills(argv[1:])
    if verb in ("-i", "--install"):
        pass
    elif verb == "add":
        interactive_scope = True
    elif verb in ("-r", "--remove", "--uninstall"):
        mode = "remove"
    elif verb in HELP:
        print(_SKILLS_HELP)
        return 0
    else:
        print(
            "错误: skills 仅支持 -c/--config、list、add、-i/--install "
            "与 -r/--remove/--uninstall"
        )
        print("用法: dotf skills -c|--config")
        print("      dotf skills list")
        print("      dotf skills add <package> [--global|--project] [选项...]")
        print("      dotf skills -i <package> [选项...]")
        return 1

    package = ""
    want_global = False
    want_project = False
    extra: list[str] = []
    i = 0
    rest = argv[1:]
    while i < len(rest):
        arg = rest[i]
        if arg == "--project":
            want_project = True
        elif arg in ("-g", "--global"):
            want_global = True
            extra.append("-g")
        elif arg == "--dry-run":
            ctx.dry_run = True
        elif arg in ("-a", "--agent", "-s", "--skill", "--subagent", "--metadata"):
            if i + 1 >= len(rest):
                raise DotfError("usage", f"错误: {arg} 需要参数")
            extra += [arg, rest[i + 1]]
            i += 1
        elif arg.startswith("-"):
            extra.append(arg)
        else:
            if package:
                raise DotfError("usage", f"错误: 多余参数 '{arg}'；一次只安装一个 package")
            package = arg
        i += 1

    if not package and mode == "add":
        print("错误: 需要 skills package")
        print("用法: dotf skills -i <package> [选项...]")
        return 1
    if want_global and want_project:
        print("错误: -g/--global 与 --project 只能二选一")
        return 1
    if interactive_scope and not want_global and not want_project:
        selected_scope = _select_skill_scope()
        if selected_scope:
            extra.insert(0, selected_scope)

    package_args: list[str] = []
    if package:
        resolver_args = ["--remove", package] if mode == "remove" else [package]
        proc = skills_map_py(*resolver_args, capture=True)
        sys.stderr.write(proc.stderr)
        if proc.returncode != 0:
            return 1
        package_args = [line for line in proc.stdout.splitlines() if line.strip()]

    skills_args = [mode, *package_args, *extra]
    print(f"==> npx skills {' '.join(skills_args)}", flush=True)
    if ctx.dry_run:
        return 0
    if shutil.which("npx") is None:
        raise DotfError("env", "错误: 未找到 npx；请先安装 Node.js/npm")
    rc = subprocess.run(["npx", "--yes", "skills", *skills_args]).returncode
    if rc != 0:
        raise DotfError("handler", f"npx skills 失败（退出码 {rc}）")
    return 0


# ============================================================
# agents skill artifact
# ============================================================

def cmd_agents_artifact(ctx: Ctx, argv: list[str]) -> int:
    kind = argv[0] if argv else ""
    verb = argv[1] if len(argv) > 1 else ""
    if kind != "skill":
        raise DotfError("usage", f"错误: 未知 agents 制品 '{kind}'")
    if verb not in ("apply", "remove"):
        print(f"用法: dotf agents {kind} apply|remove <id|alias>")
        return 1

    rest = argv[2:]
    skill_id = ""
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in ("--yes", "-y"):
            ctx.yes = True
        elif arg == "--dry-run":
            ctx.dry_run = True
        elif arg == "--continue-on-error":
            ctx.continue_on_error = True
        elif arg == "--json":
            ctx.json = True
        elif arg == "--on-conflict" or arg.startswith("--on-conflict="):
            if arg == "--on-conflict":
                i += 1
                if i >= len(rest):
                    raise DotfError("usage", "错误: --on-conflict 需要参数（block|backup）")
                value = rest[i]
            else:
                value = arg.split("=", 1)[1]
            if value not in ("block", "backup"):
                raise DotfError("usage", "错误: --on-conflict 只接受 block 或 backup")
            ctx.on_conflict = value
        elif arg == "--takeover" or arg.startswith("--takeover="):
            if arg == "--takeover":
                i += 1
                if i >= len(rest):
                    raise DotfError("usage", "错误: --takeover 需要参数（skip|backup）")
                value = rest[i]
            else:
                value = arg.split("=", 1)[1]
            if value not in ("skip", "backup"):
                raise DotfError("usage", "错误: --takeover 只接受 skip 或 backup")
            ctx.on_takeover = value
        elif arg.startswith("-"):
            raise DotfError("usage", f"错误: 未知选项 '{arg}'")
        else:
            if skill_id:
                raise DotfError("usage", f"错误: 多余参数 '{arg}'")
            skill_id = arg
        i += 1

    if not skill_id:
        print(f"错误: 需要 {kind} id")
        return 1

    action = f"{kind}.{verb}"
    proc = skills_map_py("--expand-group", skill_id, capture=True)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return 1
    group_ids = [line for line in proc.stdout.splitlines() if line.strip()]
    if group_ids:
        plan_and_run(ctx, action, modules_csv=",".join(f"skill:{g}" for g in group_ids))
        return 0
    canon = skills_map_py("--canonical", skill_id, capture=True)
    sys.stderr.write(canon.stderr)
    if canon.returncode != 0:
        return 1
    canonical_id = next((line for line in canon.stdout.splitlines() if line.strip()), skill_id)
    plan_and_run(ctx, action, modules_csv=f"skill:{canonical_id}")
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
        if _git("stash").returncode != 0:
            raise DotfError("env", "错误: git stash 失败")
        stashed = True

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
    ("dotf agents -c", "同步 agent skills + 全局指令"),
    ("dotf skills -c", "安装编目全部 skill（一手 + 锁定第三方 + OpenSpec）"),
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
