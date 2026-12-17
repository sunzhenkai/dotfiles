#!/bin/bash
# C/C++ 开发工具链（编译器 + 构建系统 + 调试）— 可选模块，默认不进 full profile
# 通过 `dotf cpp-dev -i` 显式安装。

source "$SCRIPT_DIR/scripts/lib/common.sh"

install_cpp_dev() {
  echo "---- Installing C/C++ toolchain via Homebrew ----"
  local brew_bin
  if brew_bin="$(dotf_brew_bin)"; then
    eval "$("$brew_bin" shellenv 2>/dev/null)"
  fi
  if ! command -v brew >/dev/null 2>&1; then
    echo "✗ 未找到 Homebrew，请先运行: dotf homebrew -i" >&2
    return 1
  fi
  # ctags 与 homebrew 的 universal-ctags 冲突，不重复安装；valgrind 仅支持 Linux
  local -a pkgs=(pkg-config ninja bear llvm make cmake gcc)
  if [[ "$(uname -s)" == "Linux" ]]; then
    pkgs+=(valgrind)
  fi
  brew install "${pkgs[@]}"
}
