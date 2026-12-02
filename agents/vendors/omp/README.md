# oh-my-pi (omp)

[oh-my-pi](https://github.com/can1357/oh-my-pi) coding agent CLI 的安装与配置。**本仓库不声明模型、provider、主题与密钥**；`modelRoles`、`theme`、`dev`、`update`、`setupVersion`、`symbolPreset` 等本机字段保留在 `~/.omp/agent/config.yml`。

## 安装

```shell
dotf omp -i
```

## 配置

```shell
dotf omp -c
```

通过 `dotf` 的 `merge` 策略将 [config.yml](config.yml) 递归合并到 `~/.omp/agent/config.yml`（不软链，保留本机其余字段）：

- `display.toolActivity: concise` / `display.shellVisualization: false` — 工具调用折叠为单行状态，关闭 bash 可视化大卡片
- `hideThinkingBlock: true` — 默认隐藏思考块
- `startup.quiet: true` / `startup.changelogMode: hidden` — 跳过启动欢迎屏与更新日志
- `tui.{reactions,renderSvg,renderEmbeds,autoGraph,showLinkUrl}` — 关闭气泡反应、SVG/嵌入诱导、自动图表与冗余 URL 括号
- `recap.enabled: false` / `composer.predictions: false` — 关闭空闲自动回顾与每轮预测请求

验证：

```shell
omp --version
omp config list --scope global
```
