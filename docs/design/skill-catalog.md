# Skill 编目与安装模型设计（已退役）

**状态**：已退役（2026-12）——通用 Agent Skill 分发已统一迁往 `senv skill`（`public` 分组），本仓已移除 `agents/skills.yaml`、`agents/skills.lock.yaml`、`dotf skills` 与 `dotf agents skill` 全部编目/锁/分发机制，仅保留 `agents/skills/dotfiles/` 作为 `dotfiles` skill 源码（由 `senv skill` 上游消费）以及 `openspec-*` CLI skills 本地同步。以下正文保留作为历史设计档案。

---

## 1. 目标

1. **一份编目**覆盖全部 skill：个人（一手）skill、第三方 skill（skills.sh 注册表 + GitHub 直装）。
2. 两种安装模式：**全量安装**（`dotf agents -c` 或 `dotf skills -c` 装编目 Desired Set；后者不含全局 AGENTS.md）与**手动安装**（`dotf agents skill apply <id|group>` 受管，或 `dotf skills -i <name>` npx）。
3. **无 per-entry `default` 开关**：编目内即默认全装；唯一例外是成员可写 `optional: true`——仍在编目内、可经 overlay 按需启用，但不进默认安装。彻底不想装就注释掉条目。
4. group 既是组织维度，也是 CLI 展开单位。
5. 保持不变量：未锁定第三方拒绝、lock 不可变、overlay 只改本机、remove 必须 overlay + prune。

## 2. 术语

见 `CONTEXT.md`：Skill / First-Party Skill / Third-Party Skill / Skill Group / Locked Skill / Desired Set。

## 3. 编目结构

```yaml
version: 3
lock: skills.lock.yaml

groups:
  <group-name>:
    type: first-party | third-party     # 必填
    source: registry | github           # 第三方必填
    package: <url|name>                 # 第三方必填
    skills:                             # 成员安装 id（或映射 `- id` + `optional`）；可为空
      - <skill-id>
      - id: <skill-id>
        optional: true                  # 可选：编目内但默认不装，可经 overlay / apply 启用
        aliases: [ppt]                  # 可选：CLI 短名，解析为正规 id
```

- 组声明来源属性；成员只写 id，**不可能在组内写错来源**。
- group 名兼作 CLI 展开单位：`dotf skills -i <group>` / `dotf agents skill apply <group>`。
- **没有 `default` 字段**：编目内即自动全量安装；`optional: true` 条目是唯一例外（不进默认安装，但可受管启用）。不想保留 → 注释掉条目。
- 一手组不声明 `source`/`package`；其来源是 `agents/skills/<id>/`。当前一手组为 `first-party`，只有 `dotfiles`（`dotf` CLI 的使用说明，默认全局安装）。共享 skill 已迁 `sunzhenkai/solo-skills`，以第三方组消费。
- 第三方 `source` 两值：`github`（URL/owner-repo）与 `registry`（skills.sh 名）。

### 当前编目

| group | type | source | package | 成员数 |
|---|---|---|---|---|
| `first-party` | first-party | — | `agents/skills/dotfiles` | 1 |
| `solo-skills` | third-party | github | `sunzhenkai/solo-skills` | 26（无 optional） |
| `mattpocock` | third-party | github | `mattpocock/skills` | 10（含 2 optional） |
| `archify` | third-party | github | `tt-a1i/archify` | 1 optional |
| `frontend-slides` | third-party | github | `zarazhangrui/frontend-slides` | 1 optional（别名 `ppt`） |
| `senv` | third-party | github | `solo-kingdom/senv` | 1 optional |
| `show-me` | third-party | github | `humanlayer/skills` | 1 optional |
| `taste`（注释掉） | third-party | github | `Leonxlnx/taste-skill` | 0 |

- 2026-09-29：原 first-party 组 `dotfiles` 的 15 个 skill 与第三方组 `task-flow-skills`、`agent-roster` 全部并入 `solo-skills` 组（`dotf-code-explore`→`code-explore`、`dotf-code-review`→`solo-code-review` 改名）；first-party 机制保留，`agents/skills/` 为空。
- `solo-skills` 组内全部条目默认安装（无 `optional`）：2026-12-01 去掉 `lark-cli` / `way-to-cr` / `role-review` / `ship` 的 optional 标记，并让重锁自动新增的条目直接进默认安装面。`wizard` / `to-questionnaire` / `archify` / `frontend-slides` / `senv-cli` / `show-me` 仍为 optional → 默认不装、sync 会 prune；可经 overlay `enabled_skills` 或 `dotf agents skill apply <id|alias>` 按需启用。`frontend-slides` 另有别名 `ppt`。
- `taste` 组整体注释 → 不自动装、不可经 overlay / `agents apply` 引用；其 lock 条目保留。`dotf skills -i taste-skill` 会把它当普通名字透传给 npx。

## 4. 核心决策

### D1. 组内声明来源，取消 default

- 来源属性提升到 group 级，成员只写 id。
- 编目内 = 默认要装。"不装"分两级：`optional: true` = 默认不装但可受管启用；注释 = 移出编目。
- 收益：新增一手 skill 只需加一行 id + 建目录；默认集不再分散在每条上。

### D2. source 分 `registry` 与 `github`

- `github`：`package` 为 URL 或 owner/repo；进默认集/受管安装必须被 lock 固定。
- `registry`：`package` 为 skills.sh 名；同样必须先落 lock 才能进默认集或受管安装。
- 纯 npx 直装（不落 lock）只存在于 `dotf skills -i` 通道。

### D3. 全量安装 vs 手动安装

| | 全量安装 | 手动安装 |
|---|---|---|
| 入口 | `dotf agents -c` / `dotf skills -c`（仅 skill，不含 AGENTS.md） | `dotf agents skill apply <id\|group>` / `dotf skills -i <...>` |
| 依据 | 编目内非 optional 条目 | 显式指定 + 写 overlay |
| 第三方前提 | 必须 lock | 受管路必须 lock；npx 路不要求 |
| 落 overlay | 否（optional 条目除外：启用须写 overlay） | **是**（否则下次 sync prune） |
| prune | 是（stale 且未漂） | remove 时是 |

注：`optional: true` 条目是"平时不装、偶尔受管装"的编目状态：默认全量安装跳过它们，overlay `enabled_skills` 或 `dotf agents skill apply` 可启用；注释掉的条目才完全不可受管安装（`dotf skills -i` 只当普通名字透传 npx）。

### D4. 安装目标：layout 注册表

Skill 装到哪些目录由 `src/agents/layouts.py` 的 `LAYOUTS` 单一表达，一手 / 第三方 / OpenSpec 三类来源都遍历它：

| layout | 目标 | 渲染 |
|---|---|---|
| `shared` | `~/.agents/skills/<id>/` | `{{slash:x}}` → `/x` |
| `claude` | `~/.claude/skills/<id>/` | 同 shared（Claude Code 自消费 `$ARGUMENTS`） |

owner 前缀由 `(layout, source)` 派生（`agents[:claude]-<source>:<id>`），**必须**互不重叠：runtime manifest 是全 layout 共用的一份，`apply_owned_plan` 按 owner 前缀决定保留哪些既有条目。identity 前缀为 `<base>[:claude]`。`claude` 拒绝编目 id `synced`（Claude Code 保留目录名）。`kiro` layout 已停用（2026-11），`layouts.py` 里保留注释形式。

### D5. 冲突出口

默认「先备份再继续」：owned 漂移（内容 / mode / identity）编译期改判为 update，写路径复用 `atomic_write(backup_root=...)`，旧字节留在 `${XDG_STATE_HOME:-~/.local/state}/dotf/backups/<run-id>/<home 相对路径>`；stale 且被本机修改的项备份后 prune（`backup_target(..., remove_source=True)`）；内容不等价的 Unowned Target 默认走 Takeover（同写路径 + 首次登记 ownership）。`--on-conflict=block` / `--takeover=skip` 分别收紧为报告并保留。不安全类型、manifest 不可解析、越界目标永远 fail closed。

### D6. 名字解析优先级

`dotf skills -i/-r <name>` 与 `dotf agents skill apply/remove <name>`：

1. **group 名** → 展开成员（`skills -i` 要求同组同 package，否则要求逐条）
2. **skill id 或 alias** → 单个正规 id（别名先收成编目 id）
3. **透传 npx**（仅 `dotf skills -i`）

- group 与 id 同名 → 优先 group，打印提示。
- 一手 id 走 `dotf skills -i` → 拒绝，提示改用 `dotf agents skill apply`。
- 未知 id / 编目外 → fail closed，不进 overlay。

## 5. 不变量（校验，fail closed）

1. `skills` id 全局唯一、非空、不含 `/`。
2. `type` 必须是 `first-party`/`third-party`；第三方必须有 `source`（`registry`/`github`）与 `package`；一手不得声明 `package`/`source`。
3. 一手目录集合 == 编目里 `type: first-party` 的 id 集合（双向）。
4. 编目里每个 third-party id 必须在 lock 覆盖；一手 id 不得在 lock。
5. overlay 只能启用/停用编目内 id。
6. `optional` 只允许写在成员映射上，且必须是布尔；`aliases` 只允许写在成员映射上，且必须是非空 id 列表。optional / alias 条目与其他条目一样参与 1–5 全部校验。别名不得与 skill id、group 名或其他别名冲突。

## 6. 对代码的影响

| 模块 | 变更 |
|---|---|
| `src/agents/skills_catalog.py` | schema v3：group 声明 + 成员平铺（支持 `optional: true` 与 `aliases` 映射）；无 default |
| `src/agents/layouts.py` | 安装目标注册表（shared / claude；kiro 已停用）+ owner/identity 前缀派生 |
| `src/agents/defaults.py` | `catalog_skill_ids` 取代 `selected_default_ids`；lock 校验用组 type；遍历 LAYOUTS |
| `src/agents/desired_set.py` | Desired Set = 编目非 optional ∪ overlay 启用 − 停用 |
| `src/agents/desired_ops.py` | apply 按 id 来源补齐（一手目录 / 第三方锁定获取）；逐 layout 失败摘要 |
| `src/agents/managed_runtime.py` | `on_conflict` 策略（block/backup）、`remediated` 操作、保留名守卫 |
| `src/agents/skills_map.py` | 解析读 group；`--expand-group` 供受管路展开 |
| `src/dotf_core/overlays.py` | 编目 id 从 group 成员收集 |
| `bin/dotf` | `agents skill apply/remove` 支持 group 展开；`--on-conflict` |
| `agents/skills.yaml` | 重写为 group 结构 |
| 测试 | schema / 解析 / desired-set / fixtures 全部更新 |

## 7. 已实现状态

- 编目重写完成；`taste` 与 `ui-templates` 组注释。
- `dotf skills -i <group>`、`dotf agents skill apply <group>` 组展开可用。
- 两个 layout（shared / claude）由同一注册表驱动，见 `docs/adr/0019-*`；kiro 于 2026-11 停用。
- 全量测试 606 passed。
- 2026-09-24：`ui-templates` 回到编目内并全标 optional（709cc55）。
- 2026-10-14：`ui-templates` 组从编目与 lock 移除（不再依赖 `sunzhenkai/ui-templates-skill`）。
- 2026-11-18：`ui-templates` 组恢复编目并改为默认安装（三条均不标 optional）；锁升到 `f24d4b6`，`ui-template-apply` 的 17 条 `browser_session` 审计 WARN 经逐条确认后接受。
- 2026-09-29：first-party skill 迁出至 `sunzhenkai/solo-skills`，`dotfiles` / `task-flow-skills` / `agent-roster` 三组并入单一 `solo-skills` 第三方组；first-party 机制保留（见 `openspec/changes/migrate-first-party-skills-to-solo-skills/`）。
- 2026-12-01：`solo-skills` 组去掉全部 `optional`（`lark-cli` / `way-to-cr` / `role-review` / `ship` 转默认安装）；重锁发现的新条目改为直接写 `- <id>` 进默认安装面（原为 `- id:` + `optional: true`）。
- 2026-11-06：`agents/skills/` 重新有内容：4 个项目级 skill（`dotf-init` / `dotf-install` / `dotf-check` / `dotf-repo`）合并为 first-party skill `dotfiles`，默认装到全部 layout（见 `openspec/changes/merge-dotf-skills-into-global-dotfiles/`）。

## 8. 后续可选项

- GitHub 来源 lock 升级：`make skills-lock-update`（`src/agents/lock_update.py`）。按 source 仓升到当前 HEAD，审计通过后写 `agents/skills.lock.yaml`；`-c` 仍只装 lock，不直接跟 HEAD。
- `dotf skills lock <name>` CLI 封装尚未做。
- registry 来源的 lock 获取流程。
