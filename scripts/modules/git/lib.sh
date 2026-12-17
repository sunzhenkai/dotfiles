#!/bin/bash
# Git 配置

source "$SCRIPT_DIR/scripts/lib/common.sh"

# 初始化 git 配置
setup_git() {
  echo "---- Configuring git ----"

  # pull 冲突后默认 merge（不使用 rebase）
  git config --global pull.rebase false

  # 仅在未设置 core.editor 时设置默认值，优先 nvim，不覆盖用户自定义或 $EDITOR
  if [ -z "$(git config --global --get core.editor 2>/dev/null || true)" ]; then
    if command -v nvim >/dev/null 2>&1; then
      git config --global core.editor nvim
    elif command -v vim >/dev/null 2>&1; then
      git config --global core.editor vim
    fi
  fi

  # 设置默认分支名为 main
  git config --global init.defaultBranch main

  echo "Git configured successfully!"
  echo "  user.name: $(git config --global user.name)"
  echo "  user.email: $(git config --global user.email)"
  echo "  pull.rebase: $(git config --global pull.rebase)"
  echo "  core.editor: $(git config --global core.editor)"
  echo "  init.defaultBranch: $(git config --global init.defaultBranch)"
}
