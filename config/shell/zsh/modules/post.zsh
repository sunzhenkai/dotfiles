
# dotf wrapper — 拦截 cd 子命令（需要改变当前 shell 目录）
dotf() {
  case "$1" in
    cd)
      local _dotf_dir
      _dotf_dir="$(command dotf __path)" || return $?
      [[ -n "$_dotf_dir" ]] && builtin cd "$_dotf_dir"
      ;;
    *)  command dotf "$@" ;;
  esac
}

# grepom（静态 shell 函数，走 znap eval 缓存消除每次启动子进程开销）
if command -v grepom >/dev/null 2>&1; then
  if typeset -f znap >/dev/null 2>&1; then
    znap eval grepom 'grepom dir --shell'
  else
    eval "$(grepom dir --shell)"
  fi
fi

# 单机安全追平（仅在 senv session 为 Active 时同步 senv 状态、默认 skills 与 SSH host export）
# 用法:
#   dev-sync-local                  # 立即执行本机安全追平
#   dev-sync-local --if-stale [秒]  # 距上次同步超过阈值（默认 21600 秒 = 6h）才执行
dev-sync-local() {
  local if_stale=0
  local max_age=21600
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --if-stale)
        if_stale=1
        if [[ -n "${2:-}" && "$2" == <-> ]]; then
          max_age="$2"
          shift
        fi
        ;;
      --force)
        if_stale=0
        ;;
      -h|--help)
        echo "Usage: dev-sync-local [--if-stale [seconds]] [--force]"
        return 0
        ;;
      *)
        echo "dev-sync-local: unknown option: $1" >&2
        return 2
        ;;
    esac
    shift
  done

  if ! command -v senv >/dev/null 2>&1; then
    echo "dev-sync-local: senv not found" >&2
    return 1
  fi

  local state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/dev-env-sync"
  local stamp_file="${state_dir}/last-local-sync"
  local now
  now="$(date +%s)"

  if [[ "$if_stale" -eq 1 && -f "$stamp_file" ]]; then
    local last_ts
    last_ts="$(cat "$stamp_file" 2>/dev/null || echo 0)"
    if [[ "$last_ts" == <-> && $((now - last_ts)) -lt "$max_age" ]]; then
      return 0
    fi
  fi

  if ! senv session status 2>/dev/null | grep -q 'Session: Active'; then
    echo "dev-sync-local: senv session is not Active; run 'senv-unlock' or 'senv session start' first" >&2
    return 1
  fi

  local rc=0
  senv sync --no-interactive || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    senv skill apply --default --yes || rc=$?
  fi
  if [[ "$rc" -eq 0 ]]; then
    senv host export || rc=$?
  fi
  if [[ "$rc" -eq 0 ]]; then
    eval "$(senv env export --if-session)"
    mkdir -p "$state_dir"
    printf '%s\n' "$now" > "$stamp_file"
  fi
  return "$rc"
}

# 解锁 senv 会话并按需自动追平本机滞后的涉密资产（skills / host export / env）
senv-unlock() {
  command senv session start "$@" || return $?
  dev-sync-local --if-stale
}
