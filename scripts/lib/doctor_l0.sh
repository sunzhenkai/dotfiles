#!/usr/bin/env bash
# L1 doctor 行输出辅助（由 scripts/modules/*/doctor.sh 与 dotf_core.executor source）
# L0 检查与状态映射由 src/dotf_core/executor.py 进程内实现。
# 输出行协议: pass|warn|fail|skip  <scope>: <message>

if ! type dotf_resolve_bin >/dev/null 2>&1; then
  # shellcheck source=/dev/null
  source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/bin_resolve.sh"
fi

# 样式与 executor/progress 共用同一套常量。handler 输出会被捕获再转发，
# 这里不能用 [ -t 2 ] 判断，改看 executor 推导好的 DOTF_COLOR。
DOTF_D0_OK=""; DOTF_D0_ERR=""; DOTF_D0_WARN=""; DOTF_D0_DIM=""; DOTF_D0_RST=""
if [ "${DOTF_COLOR:-}" = "always" ]; then
  if eval "$(PYTHONPATH="${DOTFILES_ROOT:-.}/src${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m dotf_core.term --shell --tty 1 2>/dev/null)"; then
    DOTF_D0_OK="${DOTF_C_OK:-}"; DOTF_D0_ERR="${DOTF_C_ERR:-}"; DOTF_D0_WARN="${DOTF_C_WARN:-}"
    DOTF_D0_DIM="${DOTF_C_DIM:-}"; DOTF_D0_RST="${DOTF_C_RESET:-}"
  fi
fi

# 状态词保持在行首（颜色码在它前面），executor 解析前会先剥离 ANSI。
dotf_doctor_line() {
  local status="$1"
  local color="$DOTF_D0_DIM"
  shift
  case "$status" in
  pass) color="$DOTF_D0_OK" ;;
  fail) color="$DOTF_D0_ERR" ;;
  warn) color="$DOTF_D0_WARN" ;;
  esac
  printf '%s%s%s  %s\n' "$color" "$status" "$DOTF_D0_RST" "$*"
}

dotf_doctor_tip() {
  printf '      %s建议: %s%s\n' "$DOTF_D0_DIM" "$*" "$DOTF_D0_RST"
}
