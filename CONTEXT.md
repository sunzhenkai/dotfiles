# Dotfiles

本机开发环境的模块化安装、配置与 Agent 运行时同步。TUI 是同一条执行管线的浏览与确认皮肤，不是第二套控制面。

## Language

### Inventory

**Module**:
`modules.yaml` 里的一条注册项，是工具与配置在 TUI 主清单中的一行。
_Avoid_: 工具, 包, package, 软件（作为清单行）, 配置项目, 项目（指单个 Module 时）

**Skill**:
通用 Agent Skill 分发已统一迁往 `senv skill`。本仓仅保留 `agents/skills/dotfiles/` 作为 `dotfiles` skill 源码（由 `senv skill` 消费），以及由 `openspec init` 本地生成的 `openspec-*` skills 同步。
_Avoid_: 插件, prompt, command（command 是另一种制品）

**Skill Layout**:
`openspec-*` CLI skill 的安装目标，清单在 `src/agents/layouts.py`：`shared`（`~/.agents/skills`）、`claude`（`~/.claude/skills`）。`kiro` layout 已停用（2026-11），保留注释形式以便恢复。每个 layout 派生各自的 `openspec` owner 前缀（`agents:openspec:` / `agents:claude-openspec:`）；历史已退役的 `agents:skill:*` / `agents:third-party:*` / `agents:kiro-*` manifest 条目会在 `dotf agents -c` 时无条件解除所有权登记而不删除磁盘文件。
_Avoid_: 工具（那是 vendor 身份，不是安装目标）, 镜像, target root（实现细节）

**Kind**:
`modules.yaml` 里模块的物种声明：`binary` 负责把软件装到本机（必须声明 install 且有 install handler），`config` 只部署配置（不得声明 install、不得有 install handler；专用 `config.sh` 仍是合法配置触点）。`artifact` 为保留值（未来制品型模块），当前校验拒绝。registry validate 强制 kind ↔ install ↔ Handler 对齐。
_Avoid_: 物种（口语）, 用 install 字段隐式表达, 第二引擎（指 agents 引擎时）

**TUI**:
显式命令 `dotf tui` 打开的交互皮肤：Modules / Status / Conflicts 三个 Tab。不占领无参数 `dotf`，v1 不替换编号点选。
_Avoid_: 控制面, 新安装器, 默认 `dotf`

### Actions

**uninstall**:
模块上与 install 对称的反动作。必须由该模块声明并提供 handler；未声明则没有这个动作。
_Avoid_: 删除, remove（作动作名）, 卸载（当它同时指软件和配置时）, 猜测卸法

**deconfig**:
模块上与 config 对称的反动作：只撤 owned 且内容仍等于上次受管 hash 的目标。可走通用所有权撤回，不必每模块手写。
_Avoid_: uninstall config, 删除配置, 清目录

**re-apply**:
对已有动作再跑一次（模块的 install / config）。不是新的生命周期动词。
_Avoid_: update, 更新（作为动作名）

**Conflict**:
owned 目标的内容 / mode / 所有权身份（identity）已不等于上次受管 hash。默认「先备份再继续」：当前字节备份到 `${XDG_STATE_HOME:-~/.local/state}/dotf/backups/<run-id>/` 后写入受管内容（反向动作则是备份后 prune）。`--on-conflict=block` 恢复严格模式：报告并保留，整份 Skill 跳过。config 部署（`dotf <module> -c`）对 owned 内容漂移同语义（环境变量 `DOTF_ON_CONFLICT`，见 ADR-0034）：默认备份后覆盖并在结果行列出备份路径，`block` 时该模块的 config 动作失败。不涵盖 Unowned Target、不安全类型、manifest 异常、越界目标。
_Avoid_: drift（当已能判定是 Conflict 时）, 损坏, 自动覆盖, 用 Conflict 指无所有权文件

**Unowned Target**:
计划要写的路径上已有常规文件，但 managed manifest 没有对应 ownership（agents sync 的 agent owner 或 config 部署的 `config:<module>`）。字节已等于将写入内容时可静默登记 ownership（adopt）；字节不等价时默认走 Takeover（先备份再接管），不得经 `--on-conflict` 解除。
_Avoid_: Conflict（那是已 owned 的漂移）, 外来文件（含糊）, 无主（口语）

**Takeover**:
把 Unowned Target（内容不等价）先 backup 再写入受管字节并首次登记 ownership 的动作。与 Conflict 的 `--on-conflict=backup` 分家；默认执行（`--takeover=backup`），`--takeover=skip`（环境变量 `DOTF_TAKEOVER`）跳过并保持冲突。一次策略覆盖整次 agents sync（instructions / bridge / OpenSpec）；config 部署（`dotf <module> -c`）同语义但默认仍为 skip + TTY 确认（见 ADR-0024）。根目录内（`target_root` 之下）的软链在默认策略下只 `unlink` 软链本身（不跟随目标）再写入受管副本，严格模式保持冲突；根目录本身软链、类型不符、foreign owner 等其余冲突不可接管，保持 fail closed。
_Avoid_: on-conflict（管 owned 漂移）, adopt（只用于字节已等价）, 强制覆盖

### Scope

**Dependent**:
`depends_on` 指向某模块的另一个模块。只要 Dependent 仍在，被依赖模块的 uninstall 必须拒绝。
_Avoid_: 级联卸载, 反向依赖（当已能说 Dependent 时）

**Uninstall Handler**:
uninstall 动作的 Handler。v1 只要求管线存在；先覆盖用户级、边界清楚的单二进制模块。`system` / `homebrew` / `sdk` / Docker 暂无此动作。
_Avoid_: 通用卸包, 猜测卸法

### Anatomy

**Handler**:
一个 Module 的约定式操作脚本，位于 `scripts/modules/<name>/`（install.sh / config.sh / doctor.sh / uninstall.sh），由 Executor 按名发现与调用；泛化原 Uninstall Handler。
_Avoid_: 操作文件, 模块脚本, tools/<name>.sh 散件（已并入 Handler 目录）

**Executor**:
约定式调度层：读 modules.yaml，按名发现并调用 Handler 与 config 部署，自身不含模块专属逻辑。
_Avoid_: 操作文件执行器, 安装器, 调度器（与 planner 混称）

### Surfaces

**CLI**:
脚本与自动化的对外入口。模块正/反动作必须先有 CLI，TUI 只调用它们。
_Avoid_: 旧入口, 旁路, 仅 TUI 能做的动作
