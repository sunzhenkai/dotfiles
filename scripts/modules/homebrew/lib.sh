#!/bin/bash
# Homebrew 安装和配置

source "$SCRIPT_DIR/scripts/lib/common.sh"


# 设置 brew PATH
setup_brew_path() {
  # 如果 brew 命令已可用，直接返回
  if command -v brew &>/dev/null; then
    return 0
  fi

  # 候选路径见 common.sh 的 DOTF_BREW_CANDIDATES
  local brew_path
  if brew_path="$(dotf_brew_bin)"; then
    local bin_dir
    bin_dir="$(dirname "$brew_path")"
    export PATH="$PATH:$bin_dir"
    echo "Found brew at: $brew_path"
    return 0
  fi
}

# 默认 Homebrew taps
ensure_homebrew_taps() {
  setup_brew_path
  command -v brew &>/dev/null || return 0

  local tap="solo-kingdom/tap"
  local url="https://github.com/solo-kingdom/homebrew-tap"

  if brew tap 2>/dev/null | grep -qxF "$tap"; then
    echo "Homebrew tap 已存在: $tap"
    return 0
  fi

  echo "添加 Homebrew tap: $tap"
  brew tap "$tap" "$url"
}

# 检查并安装 Homebrew
install_homebrew() {
  if ! command -v brew &>/dev/null; then
    echo "Homebrew not found, installing..."
    # 可用 DOTF_HOMEBREW_INSTALL_REF 固定到 tag/commit
    dotf_fetch_run "https://raw.githubusercontent.com/Homebrew/install/${DOTF_HOMEBREW_INSTALL_REF:-HEAD}/install.sh"
    setup_brew_path
  else
    echo "Homebrew is already installed"
  fi
}

# 通过 Homebrew 安装常用软件
init_homebrew() {
  echo "---- Installing packages via Homebrew ----"

  # 自包含 OS 检测（不依赖 system.sh 的全局 $ID）
  local _os_id=""
  if [[ "$OSTYPE" =~ ^darwin ]]; then
    _os_id="darwin"
  elif [ -f "/etc/os-release" ]; then
    _os_id=$(. /etc/os-release && echo "$ID")
  elif [ -f "/etc/arch-release" ]; then
    _os_id="arch"
  fi

  # 跨平台 CLI 工具（单次批量安装，减少 Ruby 启动与依赖求解开销）
  # 注：codex/opencode 归各自模块安装；Linux 下基础系统库（curl/wget/pkg-config/imagemagick/bison/flex/xclip）归 system 模块
  local -a core_pkgs=(
    watch fswatch htop tree nmap
    bat the_silver_searcher perl universal-ctags
    fd fzf ripgrep nvim
    luarocks hunspell tectonic ghostscript poppler resvg
    yazi ffmpeg sevenzip jq zoxide chafa
    mise tmux zsh uv k9s
    nushell fish starship
    lazygit gitui
    openjdk@17
    gotests
  )
  if [[ "$_os_id" == "darwin" ]]; then
    core_pkgs+=(wget curl imagemagick pkg-config mysql-client bison flex pngpaste)
  fi
  brew install "${core_pkgs[@]}"

  # ghostty 仅在 macOS 上通过 cask 安装
  if [[ "$_os_id" == "darwin" ]]; then
    brew install --cask ghostty
  fi

  echo "Homebrew 软件包安装完成！"
}
