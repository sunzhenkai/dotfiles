#!/bin/bash
# Codex CLI 与 codex-acp 适配器安装

source "$SCRIPT_DIR/scripts/lib/common.sh"

_codex_install_npm_pkg() {
  local pkg="$1"
  if type dotf_npm_install_global >/dev/null 2>&1; then
    dotf_npm_install_global "$pkg" --fallback-official
  else
    npm install -g "$pkg" || npm install -g "$pkg" --registry=https://registry.npmjs.org || return 1
    if command -v mise >/dev/null 2>&1; then
      mise reshim >/dev/null 2>&1 || true
    fi
  fi
}

install_codex_cli() {
  echo "正在安装 Codex CLI..."
  _codex_install_npm_pkg "@openai/codex"
}

install_codex_acp() {
  echo "正在安装 Codex ACP 适配器 (@agentclientprotocol/codex-acp)..."
  _codex_install_npm_pkg "@agentclientprotocol/codex-acp"
}

install_codex() {
  install_codex_cli && install_codex_acp
}
