# git config

`dotf git -c` 将本目录下的 `config` 安装到 `~/.config/git/config`（Git 原生 XDG 配置路径，无需手动在 `~/.gitconfig` 中 `include`）。

机器专属信息（如 `[user]` 姓名/邮箱、本地凭证）仍保留在 `~/.gitconfig` 中，其优先级高于 `~/.config/git/config`。

