# AGENTS.md

## 改动顺序：仓库优先

- 配置、默认值、模块行为等**应先改当前仓库**（模板 / vendor / 源码 / 测试），以便跨机器复用与可审计。
- 本机生效是第二步：需要时再跑 `dotf <module> -c` / `-i` 等，把仓库产物下发到本机；**不要**先手改 `~/.…` 安装产物再回头补仓库。
- 本机独有偏好（模型、主题、密钥、未托管键）仍留本机，不写进仓库。

## Skills 目录约定

- **通用 Agent Skill 分发已统一迁往 `senv skill`**（本仓已移除 `agents/skills.yaml`、`agents/skills.lock.yaml` 与 `dotf skills` / `dotf agents skill` 分发逻辑）。`dotf agents -c` 仅同步全局 `AGENTS.md`、Antigravity `~/.gemini/config/skills.json` 桥接，以及本机 `openspec init` 生成的 `openspec-*` skills。
- `.agents/skills/`：保留 `.openspec-target` 标记供 `skill-hygiene` 校验，不再存放 `update-external-skills` 等旧维护 skill。
- `agents/skills/dotfiles/`：保留为 `dotfiles` skill 的唯一源码目录（由 `senv skill` 作为上游拉取并全局分发）。`SKILL.md` 只留路由与不变量，细节在 `references/{safety,init,install,check,repo}.md`。功能改动（新模块/命令、CLI 语义变化、sync 行为、开发流程变化）时同步更新；纯文案或示例微调不必动。改完推送后经 `senv skill pull dotfiles && senv skill apply` 在本机生效。

## 全局 AGENTS.md 安装

- 全局指令源在 `agents/instructions/`（`AGENTS.md` 正文 + `install.yaml` 目标表）；`dotf agents -c` 会安装到 `~/.agents/AGENTS.md`（omp / kimi 读）、`~/.codex/AGENTS.md`、Cursor 用户级 `~/.cursor/rules/00-dotf-global.mdc`、Claude Code 的 `~/.claude/CLAUDE.md`（opencode 的全局指令发现也加载它）、pi 的 `~/.pi/agent/AGENTS.md`、Qoder CLI 的 `~/.qoder/AGENTS.md`，以及 Antigravity 的 `~/.gemini/GEMINI.md`。安装产物不要手改。
- 漂移检查复用同一 instruction planner：`dotf agents --doctor` 的 `instructions` 段，以及 `dotf tui` 的 Status / Conflicts 面板（聚合 `agents:instructions:` 漂移）。不要在消费侧另写近似逻辑。

## src/ 布局约定

- `src/` 根级只允许包目录与唯一豁免 `src/ensure_pyyaml.py`——它必须在缺 PyYAML 时、任何包 `__init__`（可能间接触发 yaml 导入）之前可导入，因此不可收进包内。`registry validate` 会拒绝其他根级散模块；新代码进 `dotf_cli` / `dotf_core` / `dotf_tui` / `agents` 四个包。

## Agent skills

### Issue tracker

Issues 与 specs 以 markdown 文件存放在 `.scratch/<feature>/`。详见 `docs/agents/issue-tracker.md`。

### Domain docs

single-context。详见 `docs/agents/domain.md`。
