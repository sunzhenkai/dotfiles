# git config

`dotf git -c` 将本目录下的 `config` 与 `hooks/` 安装到 `~/.config/git/`（Git 原生 XDG 配置路径，无需手动在 `~/.gitconfig` 中 `include`）。

机器专属信息（如 `[user]` 姓名/邮箱、本地凭证）仍保留在 `~/.gitconfig` 中，其优先级高于 `~/.config/git/config`。

## 公开仓隐私防泄露钩子（`hooks/pre-push`）

- 钩子脚本本身**不含任何私有数据**；仅当推送目标命中公开托管域（默认 `github.com` / `gitlab.com` / `bitbucket.org` / `codeberg.org`，可通过 `GIT_PUBLIC_PRIVACY_HOSTS` 覆盖）且本机存在正则词表 `~/.agent-state/security/public-denylist.regex`（可通过 `GIT_PUBLIC_DENYLIST_FILE` 覆盖）时生效。
- 词表文件不存在时自动跳过；确认为误报时可用 `ALLOW_PUBLIC_PRIVACY_OVERRIDE=1 git push ...` 单次放行。

