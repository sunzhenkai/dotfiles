#!/bin/bash
# Codex CLI 安装

source "$SCRIPT_DIR/scripts/lib/common.sh"

install_codex() {
  echo "正在安装 Codex CLI..."
  if type dotf_npm_install_global >/dev/null 2>&1; then
    dotf_npm_install_global "@openai/codex"
  else
    npm install -g @openai/codex
    if command -v mise >/dev/null 2>&1; then
      mise reshim >/dev/null 2>&1 || true
    fi
  fi
}
