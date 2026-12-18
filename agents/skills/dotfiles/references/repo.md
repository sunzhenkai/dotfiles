# 改本仓（开发）

在本仓库提交改动时读本节。使用类操作（装机器、配模块）不在本节。

## 代码布局

| 路径 | 作用 |
|---|---|
| `bin/dotf` | CLI 入口 |
| `src/dotf_cli/` | argparse、dispatch、select、plan/report 输出 |
| `src/dotf_core/` | `registry`（modules.yaml 读取/校验）、`planner`、`config`、备份 |
| `src/dotf_tui/` | TUI 管理面（Modules / Status / Conflicts，复用同一 planner） |
| `src/agents/` | agents 同步（instructions / antigravity_bridge / openspec_skills / doctor / managed_runtime） |
| `scripts/` | 模块 handler（`scripts/modules/<name>/{install,config,doctor,uninstall}.sh`）、`bootstrap.sh` |
| `agents/` | `dotfiles` skill 源码（`agents/skills/dotfiles/`，供 `senv skill` 消费）、全局指令源（`agents/instructions/`）、`runtime.yaml`、`vendors/`、`env/` |
| `modules.yaml` / `profiles.yaml` | 模块与 profile 真相源 |
| `docs/` | 使用文档、`docs/design/` 设计稿、`docs/adr/` 决策 |

`src/` 根级只允许包目录，唯一豁免 `src/ensure_pyyaml.py`（必须在任何包 `__init__` 之前可导入）。

## 常用命令（仓库根执行）

```bash
make registry               # modules.yaml 结构 / kind↔install↔handler 对齐校验
make test                   # pytest
make shellcheck             # shellcheck 校验
make ci                     # 全量 CI（registry / test / shellcheck / secret-scan / skill-hygiene / acceptance / smoke / bash32）
```

## 模块改动

新增/改模块要同时动：`modules.yaml`（字段见文件头注释）、`scripts/modules/<name>/` 下的 handler、必要时 `profiles.yaml`。禁止字段：`script/command/handler/function/exec/run`。

- `kind: binary` 必须有 install handler 与 doctor（`system` / `homebrew` / `fonts` 例外）
- `config` 声明必须显式给 `source/target/strategy/writeable/sensitive/target_mode/preserve/exclude`，`strategy: symlink` 只用于注册表显式声明的只读目标
- `enabled: false` 的模块不参与 `-a` 与 profile，仍可点名执行
- `aliases` 可选，给模块加 CLI 短名（正规模块名永远优先）；不得与任何模块名或其它模块的别名重复
- 包管理安装脚本默认优先使用本机已配置的国内镜像源，失败后再回退官方源，不硬编码海外官方源

## skill 源码与全局指令改动

> 通用 Agent Skill 分发已统一迁往 `senv skill`（本仓不再维护 `agents/skills.yaml`、`agents/skills.lock.yaml` 或 `dotf skills` / `dotf agents skill`）。

| 要改什么 | 改哪 | 生效方式 |
|---|---|---|
| 本仓 CLI 使用说明（`dotfiles` skill 源码） | `agents/skills/dotfiles/`（`SKILL.md` + `references/`） | 推送后由 `senv skill pull dotfiles && senv skill apply` 分发 |
| 全局 `AGENTS.md` 正文与目标表 | `agents/instructions/AGENTS.md`、`agents/instructions/install.yaml` | `dotf agents -c` |
| OpenSpec 阶段 skills | 升级本机 `openspec` CLI | `dotf agents -c` |

- 安装产物（`~/.agents/AGENTS.md`、`~/.claude/CLAUDE.md`、`openspec-*` 等）不要手改；漂移由 `dotf agents -d --deep` 报出。
- `runtime.yaml` 的 `sidecars` 决定 `openspec-*` 同步的 allowlist；`patches/`、`evals/`、`experience/`、`evolutions/`、`authoring/` 会被排除。
- `dotfiles` skill 的源码只有一个：`agents/skills/dotfiles/`。不要在 `.agents/skills/` 下放同名副本（`.agents/skills/` 仅保留 `.openspec-target`）。

## 已知口径冲突

- **指令文件 mode**：instructions 运行时按源文件执行位派生 deployed mode（有执行位→755，否则 644），而 L1 安全审计要求 `sensitive: true` 目标内文件 0600。两者对同一文件互斥：手工 0600 会被记为 `owned target mode was modified locally`，下次 `dotf agents -c` 写回 644。现状按 644 落定，**不要手工 chmod 指令文件**；上游二选一待定：①对 sensitive 目标的指令部署派生 0600，②安全检查豁免 instructions 运行时管理的文件。
- **JSONC 与严格 JSON**：`declared-formats` 审计按严格 JSON 解析，而部分工具（如 zed）的 settings 允许尾逗号/注释；这类 malformed 属工具格式约定，不是配置损坏，不要为此改文件。

## 测试与文档同步

- 改 CLI 行为 / 新增命令 / 语义变化：同步 `agents/skills/dotfiles/`（本 skill）与 `docs/Dotfiles.md`、`README.md`。
- 改 L0/L1 检查语义（doctor 边界、权限、fail-fast）：同步 `docs/design/doctor-check-contract.md`。
- 改部署或模块清单：同步 `agents/README.md` 的布局图。
- `tests/test_ci_contract.py` 会断言若干文档句子仍在（防止写回旧语义），改文档时别删这些句子。

## 提交约定

- 提交说明写原因，格式跟随 `git log` 既有风格（如 `agents: 第三方身份改按条目粒度，删除退役兼容层`）。
- 不把 agent 加为 co-author。
- 开源仓库：提交前确认没有密钥、内部主机名、内网 URL。新增公开仓首次 push 前跑全历史扫描。
- 大改动走 OpenSpec（`openspec/`）：proposal → design → tasks → specs delta；`openspec validate <change> --strict` 必须过。
