#!/bin/bash
# git-delta 安装与配置
# 为 git diff/show/log/blame 提供语法高亮的分页器
# 项目: https://github.com/dandavison/delta

source "$SCRIPT_DIR/scripts/lib/common.sh"

install_delta() {
  local brew_bin=""
  if brew_bin="$(dotf_brew_bin 2>/dev/null)"; then
    eval "$("$brew_bin" shellenv 2>/dev/null)"
  fi

  echo "---- Installing git-delta ----"

  # 安装 git-delta（优先 Homebrew，Linux 回退系统包管理器）
  if ! command -v delta &>/dev/null; then
    if command -v brew &>/dev/null; then
      echo "通过 Homebrew 安装 git-delta..."
      brew install git-delta
    elif command -v pacman &>/dev/null; then
      sudo pacman -S --needed --noconfirm git-delta
    elif command -v apt-get &>/dev/null; then
      sudo apt-get install -y git-delta
    elif command -v dnf &>/dev/null; then
      sudo dnf install -y git-delta
    else
      echo "✗ 未找到 Homebrew 或受支持的系统包管理器，请先运行: dotf homebrew -i" >&2
      return 1
    fi
  else
    echo "git-delta 已安装: $(delta --version 2>&1 | head -1)"
  fi

  echo ""
  echo "---- Configuring git to use delta ----"

  # 将 git 的 diff/show/log/blame 输出交给 delta 渲染
  git config --global core.pager delta

  # 交互模式（如 git add -p）下的 diff 过滤器
  git config --global interactive.diffFilter "delta --color-only"

  # delta 行为配置
  git config --global delta.navigate true        # n/N 在 diff 块间跳转
  git config --global delta.line-numbers true    # 显示行号
  git config --global delta.side-by-side false   # 默认非并排（可 delta -s 临时开启）

  # 冲突展示样式（zdiff3 同时显示 base，便于解决冲突）
  git config --global merge.conflictStyle zdiff3

  # 代码移动检测着色
  git config --global diff.colorMoved default

  echo ""
  echo "✔ git-delta 安装并配置成功！"
  echo "  core.pager:             $(git config --global core.pager)"
  echo "  interactive.diffFilter: $(git config --global interactive.diffFilter)"
  echo "  delta.navigate:         $(git config --global delta.navigate)"
  echo "  delta.line-numbers:     $(git config --global delta.line-numbers)"
  echo "  delta.side-by-side:     $(git config --global delta.side-by-side)"
  echo "  merge.conflictStyle:    $(git config --global merge.conflictStyle)"
  echo "  diff.colorMoved:        $(git config --global diff.colorMoved)"
  echo ""
  echo "试试: git diff / git show / git log -p"
}
