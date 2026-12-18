# Shared agent runtime

跨 Grok / Cursor / OpenCode / Codex / Kimi Code / Pi / ZCode / Claude Code / Antigravity 等工具的 **全局指令、桥接、OpenSpec CLI skills 与环境诊断真相源**。

> **通用 Agent Skill 分发已统一迁往 `senv skill`**（原 `agents/skills.yaml`、`agents/skills.lock.yaml`、`dotf skills` 与 `dotf agents skill` 已从本仓移除）。本仓仅保留 `agents/skills/dotfiles/` 作为 `dotfiles` skill 源码（由 `senv skill` 消费），以及由本机 `openspec init` 生成的 `openspec-*` skills 同步。

## 统一入口（推荐）

**边界**：`agents` 负责聚合 CLI 安装计划与全局指令 / Antigravity 桥接 / OpenSpec skills 同步；单工具模块只安装或配置各自的工具。

```shell
dotf agents -i                 # 计划展开为各 agent CLI 的独立 install 动作
dotf grok -i                   # 仅安装 Grok Build CLI（别名 cursor）
dotf agents -c                 # 同步全局 AGENTS.md + Antigravity 桥接 + OpenSpec CLI skills（~/.agents/skills + ~/.claude/skills）
dotf agents -d                 # L0 诊断
dotf agents -d --deep          # L0 + agents L1 深度诊断
dotf agents -d --deep --json   # 深度诊断 JSON（凭据脱敏）
dotf agents -cd                # 先同步再诊断
scripts/modules/agents/sync.sh all
PYTHONPATH=src python3 src/agents/doctor.py
```

## 布局

```text
agents/
  skills/dotfiles/SKILL.md         # dotfiles skill 源码（由 senv skill 消费分发）
  skills/dotfiles/references/      # dotfiles skill 参考手册
  instructions/AGENTS.md           # 全局 agent 指令（用户级，跨项目）
  instructions/install.yaml        # 安装目标（~/.agents、Codex、Cursor rules、Claude Code、pi、Qoder、Antigravity）
  runtime.yaml                     # OpenSpec runtime allowlist（排除 authoring 目录）
  vendors/<tool>/                  # 工具专属 settings / 生成物
  env/                             # profiles / env 检查 / security 真相源
  README.md
```

工具专属 settings 放在 `agents/vendors/<tool>/`。
env / security 真相源在 `agents/env/`，由单一脚本包 `src/agents/` 编排，不要手写多源漂移。

## 同步范围

`dotf agents -c`（委托 `src/agents/sync_all.py`）依次执行三个阶段：

1. **全局 `AGENTS.md`（`instructions.py`）**：安装到 `~/.agents/AGENTS.md`、`~/.codex/AGENTS.md`、Cursor 用户级 `~/.cursor/rules/00-dotf-global.mdc`、Claude Code 的 `~/.claude/CLAUDE.md`（opencode 也加载它）、pi 的 `~/.pi/agent/AGENTS.md`、Qoder CLI 的 `~/.qoder/AGENTS.md`，以及 Antigravity 的 `~/.gemini/GEMINI.md`。漂移在 doctor 的 `instructions` 段与 TUI 的 Status / Conflicts 面板可见。
2. **Antigravity 桥接（`antigravity_bridge.py`）**：检测到 Antigravity 时将 `agents/vendors/antigravity/skills.json` 展开 `@HOME@` 写入 `~/.gemini/config/skills.json`，指向 `~/.agents/skills`；未安装时跳过。也可单独用 `dotf agy -c` / `dotf antigravity -c` 部署。
3. **OpenSpec CLI skills（`openspec_skills.py`）**：调用本机 `openspec init --tools cursor` 生成 `openspec-*` 阶段 skills，按 `src/agents/layouts.py` 安装到两个 layout（缺少 `openspec` CLI 时只警告不阻断）：

| layout | 目标 | owner 前缀 |
|---|---|---|
| `shared` | `~/.agents/skills/<id>/` | `agents:openspec:` |
| `claude` | `~/.claude/skills/<id>/` | `agents:claude-openspec:` |

执行结束后自动清理 `agents-manifest.json` 中已退役的旧 skill / layout 所有权登记（`agents:skill:*`、`agents:claude-skill:*`、`agents:third-party:*`、`agents:claude-third-party:*`、`agents:kiro-*`），**绝不删除磁盘上的文件**，便于旧机平滑移交 `senv skill`。

## 冲突与接管

**Conflict** = owned 目标的内容 / mode / 所有权身份（identity）已不等于上次受管 hash。默认 **先备份再继续**：当前字节备份到 `${XDG_STATE_HOME:-~/.local/state}/dotf/backups/<run-id>/` 后写入受管内容。`--on-conflict=block` 恢复严格模式：报告并保留，`RESULT` 为 failed。

**Unowned Target**（无 ownership）内容不等价时走 **Takeover**，不经 `--on-conflict`，默认执行：先备份再写入并登记 ownership。`--takeover=skip` 跳过并保持冲突。

字节已等价的 unowned 仍静默 adopt。不安全类型（symlink 等）、manifest 异常、越界目标仍整项 fail closed。

```bash
dotf agents -c                                        # 默认：冲突先备份再继续
dotf agents -c --on-conflict=block --takeover=skip    # 严格模式：冲突即跳过
dotf agents -c --verbose                              # 需要逐文件流水时
```

共享 sync：`dotf agents -c`。单工具 `dotf <tool> -c` 只应用 vendor 配置，不隐式全量 sync。
本仓库不声明 LLM provider / 模型 / 密钥（见 `docs/adr/0017-remove-ai-provider-config.md`），vendor 配置只含工具行为、内置 agent 的中文 system 提示等稳定内容。

**不要手改** `~/.agents/AGENTS.md`、`~/.claude/CLAUDE.md` 等由本系统生成的文件；全局指令请改 `agents/instructions/` 后重跑 `dotf agents -c`，OpenSpec 阶段 skill 请升级 CLI 后重跑 `dotf agents -c`。

## Managed ownership 与冲突

`dotf agents -c` 先生成无网络、无 secret lookup、无写盘的 plan；确认后才写 HOME。runtime bundle 由 `${XDG_STATE_HOME:-$HOME/.local/state}/dotf/` 下的版本化 managed manifest 记录 owner、source identity 与 hash。只有上次 owned 且仍匹配 managed hash 的 stale 项会被静默 prune；本机改写过的 stale 项备份后 prune；未托管同名项或本机改写默认先备份再覆写（`--on-conflict=block` / `--takeover=skip` 可恢复「报告并保留」）。`patches/`、`evals/`、`experience/`、`evolutions/` 等 authoring 数据不属于默认 runtime bundle。

## TUI manager (`dotf tui`)

`dotf tui` 是模块与状态漂移的**管理页面**，不是 plan-only 皮肤：

- **顶部 tab**：`Tab` / `Shift+Tab`（或 `l` / `h`）切换 Modules / Status / Conflicts；`1`-`3` 直达；默认落在 Modules 清单
- **单行一项**：每个模块占一行；不再被 install / config / deconfig 等动作稀释
- **状态栏**：光标所在行显示已声明动作快捷键（`i` install / `c` config / `d` deconfig / `u` uninstall / `D` doctor；按 `?` 看完整帮助）
- **批量**：`space` 勾选多行（`[x]` 高亮）后 `Enter` 在 TUI 内一次性跑；`Ctrl-x` 清空勾选（y/N，默认 N）
- **过滤 / 跳转**：按 `/` 进入过滤；`j`/`k` 上下移动；`Ctrl-d`/`Ctrl-u` 半屏；`g g` 顶、`G` 底；`Esc` 清空过滤
- **危险动作二次确认**：`u` / `d` 在按下后弹 y/N 确认，默认 `N`
- **状态来源**：`XDG_STATE_HOME/dotf/modules-state.yaml`（模块 install/config 事实）+ managed manifest（漂移）。TUI 只读不写
- **全局 AGENTS.md 漂移**：Status / Conflicts 面板复用 instruction planner 聚合 `agents:instructions:` 漂移，与 doctor 的 `instructions` 段同源
- **退出回显**：TUI 退出时在 stdout 打印本会话改动清单（或 "本会话无改动"）

约束：
- 仅在 TTY 下打开；非 TTY 立即失败并指向 CLI
- 缺 Textual 时失败并指向 `mise exec -- pip install textual`
- TUI 不直接写 HOME / overlay / state / manifest；所有改动通过 `bin/dotf` 子命令
