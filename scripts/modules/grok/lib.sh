#!/bin/bash
# Grok Build CLI (grok) 安装

# shellcheck source=scripts/lib/common.sh
source "$SCRIPT_DIR/scripts/lib/common.sh"

_grok_ensure_path() {
  case ":$PATH:" in
    *":${HOME}/.local/bin:"*) ;;
    *) export PATH="${HOME}/.local/bin:${PATH}" ;;
  esac
  case ":$PATH:" in
    *":${HOME}/.grok/bin:"*) ;;
    *)
      if [ -d "${HOME}/.grok/bin" ]; then
        export PATH="${HOME}/.grok/bin:${PATH}"
      fi
      ;;
  esac
}

# 判断 grok 是否真实可执行（不被悬空 symlink 欺骗）
_grok_cli_resolvable() {
  local resolved candidate
  resolved="$(command -v grok 2>/dev/null || true)"
  if [ -n "$resolved" ] && [ -e "$resolved" ] && [ -x "$resolved" ]; then
    printf '%s\n' "$resolved"
    return 0
  fi
  for candidate in "${HOME}/.local/bin/grok" "${HOME}/.grok/bin/grok"; do
    if [ -e "$candidate" ] && [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

install_grok_cli() {
  local resolved_path=""
  _grok_ensure_path

  if resolved_path="$(_grok_cli_resolvable)"; then
    echo "Grok Build CLI 已安装: $resolved_path"
    return 0
  fi

  echo "正在安装 Grok Build CLI (grok)..."
  dotf_fetch_run https://x.ai/cli/install.sh
  _grok_ensure_path

  if resolved_path="$(_grok_cli_resolvable)"; then
    echo "✓ Grok Build CLI 已就绪: $resolved_path"
    echo "  运行 dotf grok -c 部署 ~/.grok/config.toml 配置"
    return 0
  fi
  echo "⚠️  安装完成但未找到 grok，请确认 ~/.local/bin 或 ~/.grok/bin 已在 PATH 中"
  return 1
}
