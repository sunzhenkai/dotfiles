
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
