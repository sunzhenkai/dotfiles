# kitty

本目录为 **Kitty** 终端配置，由 WezTerm 配置迁移并持续维护；原始 WezTerm 配置仍保留在仓库 `wezterm/` 供对照。

## 文档

| 文档 | 说明 |
|------|------|
| [USAGE.md](USAGE.md) | **使用说明**：安装、日常操作、SSH 图像预览、改配置与文档索引 |
| [keybindings.md](keybindings.md) | 快捷键：迁移后的 `Ctrl+a` 风格前缀、子模式与 Kitty 默认键补充 |
| [configuration-zh.md](configuration-zh.md) | 配置项按功能整理的中文摘要（完整选项以官方为准） |
| [ADR-0010](../../../docs/adr/0010-keep-kitty-default-term.md) | 保持默认 `TERM=xterm-kitty`，远程装 terminfo 而不是本机降级 |
| [kitty.conf 官方手册](https://sw.kovidgoyal.net/kitty/conf/) | 上游完整说明 |

## 应用方式

Kitty 使用注册表声明的 `copy` 策略。先预览，再将配置安装为 HOME 下的真实目录：

```shell
dotf kitty -c --dry-run
dotf kitty -c --yes
```

`~/.config/kitty` 不会链接回仓库，因此 Kitty 写入的本机状态不会反向进入源码。修改本仓库中的 Kitty 配置后，需要重新运行 `dotf kitty -c` 才会同步到 HOME。

本目录中的 **`macos-launch-services-cmdline`** 用于在 **macOS 上从 GUI 启动** 时附加 `--start-as=fullscreen`；说明见 [USAGE.md](USAGE.md) 第 2 节。

## 生成默认参考配置（可选）

```shell
kitty +runpy 'from kitty.config import *; print(commented_out_default_config())'
```

## 验证配置（建议）

```shell
kitty --version
kitty --debug-config
```

在已运行的 Kitty 中可使用 **`Ctrl+Shift+F5`** 重载配置。

## Smart Paste（粘贴/拖拽文件与图片自动上传 OSS/S3）

`dotf kitty -c` 会同步 `smart_paste.py`、`paste-actions.py` 与 `smart_paste.toml.example` 到 `~/.config/kitty/`，并接管 `Cmd+V`（macOS）、`Ctrl+Shift+V`（Linux）与窗口文件拖拽：

- 剪贴板为普通文本，或未配置对象存储信息时，静默回退 Kitty 原生粘贴；
- 剪贴板为文件或截图/图片时，后台异步上传到对象存储并将 URL 写入当前终端窗口；
- 拖拽文件进入 Kitty 窗口时，由 `paste-actions.py` 拦截上传并替换为 URL（可用 `upload_on_drop = false` 关闭）；
- `Cmd+Shift+V` 保留为强制原生粘贴（跳过上传与拖拽拦截）。

### 配置方式（优先级：环境变量 > 配置文件 > 默认值）

1. **配置文件**（推荐，macOS GUI 启动 Kitty 时同样生效；已加入 `modules.yaml` 的 `preserve`，`dotf kitty -c` 不会覆盖）：
   ```shell
   cp ~/.config/kitty/smart_paste.toml.example ~/.config/kitty/smart_paste.toml
   chmod 600 ~/.config/kitty/smart_paste.toml
   ```
2. **专属环境变量**（统一前缀 `KITTY_SMART_PASTE_`，可覆盖配置文件同名字段）：
   - `KITTY_SMART_PASTE_CONFIG`：自定义配置文件路径
   - `KITTY_SMART_PASTE_ENABLED`：`true` / `false`
   - `KITTY_SMART_PASTE_BACKEND`：`s3`（默认，纯 Python 标准库 SigV4 直传，兼容 OSS/S3/R2/MinIO）/ `rclone` / `ossutil`
   - `KITTY_SMART_PASTE_ENDPOINT`、`KITTY_SMART_PASTE_BUCKET`、`KITTY_SMART_PASTE_REGION`
   - `KITTY_SMART_PASTE_ACCESS_KEY_ID`、`KITTY_SMART_PASTE_ACCESS_KEY_SECRET`、`KITTY_SMART_PASTE_SESSION_TOKEN`
   - `KITTY_SMART_PASTE_PUBLIC_BASE_URL`、`KITTY_SMART_PASTE_PREFIX`、`KITTY_SMART_PASTE_PATH_STYLE`、`KITTY_SMART_PASTE_TIMEOUT`
   - `KITTY_SMART_PASTE_PRESIGN_EXPIRES`：私有 Bucket Presigned GET URL 过期秒数（默认 `0` 返回公开直链；如设 `86400` 表示 24h 签名链接）
   - `KITTY_SMART_PASTE_MAX_FILE_SIZE_MB`：单文件体积上限 MB（默认 `100`；`0` 不限制）
   - `KITTY_SMART_PASTE_BLOCKED_PATTERNS`：逗号分隔的文件名/路径 glob 黑名单（默认空）
   - `KITTY_SMART_PASTE_UPLOAD_ON_DROP`：`true`（默认）/ `false`
   - `KITTY_SMART_PASTE_RCLONE_REMOTE`、`KITTY_SMART_PASTE_OSSUTIL_PROFILE`、`KITTY_SMART_PASTE_LOG_FILE`
