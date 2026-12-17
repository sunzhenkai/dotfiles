#!/usr/bin/env bash
# 二进制解析辅助（Bash 3.2 兼容）：识别失效的 mise shim 与悬空符号链接。

dotf_is_mise_shim() {
  local path="$1"
  local mise_data
  mise_data="${MISE_DATA_DIR:-${XDG_DATA_HOME:-${HOME}/.local/share}/mise}"
  case "$path" in
    "${mise_data}/shims/"* | "${HOME}/.local/share/mise/shims/"* | */mise/shims/*)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

dotf_resolve_bin() {
  local bin_name="$1"
  local old_ifs dir candidate mise_real

  # 遍历整个 PATH：若靠前命中失效 mise shim，继续探测后续有效二进制。
  old_ifs="$IFS"
  IFS=':'
  # shellcheck disable=SC2086
  set -- $PATH
  IFS="$old_ifs"

  for dir in "$@"; do
    [ -n "$dir" ] || continue
    candidate="${dir%/}/${bin_name}"
    if [ ! -f "$candidate" ] || [ ! -x "$candidate" ]; then
      continue
    fi
    if dotf_is_mise_shim "$candidate"; then
      if command -v mise >/dev/null 2>&1; then
        mise_real="$(mise which "$bin_name" 2>/dev/null || true)"
        if [ -n "$mise_real" ] && [ -f "$mise_real" ] && [ -x "$mise_real" ]; then
          printf '%s\n' "$mise_real"
          return 0
        fi
      fi
      continue
    fi
    printf '%s\n' "$candidate"
    return 0
  done

  return 1
}
