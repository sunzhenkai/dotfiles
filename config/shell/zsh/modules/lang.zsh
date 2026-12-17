# =============================================================================
# Language runtimes & version managers
# 约定：mise 为主运行时管理器（shims 保留每目录 .mise.toml 切换能力）；
# 旧 nvm/conda 按需懒加载，避免启动阻塞与静默覆盖 mise Python/Node。
# =============================================================================

# nvm（懒加载，仅当未用 mise 且存在 ~/.nvm 时暴露按需入口）
if [[ -z "${NVM_DIR:-}" && -s "$HOME/.nvm/nvm.sh" ]]; then
  export NVM_DIR="$HOME/.nvm"
  nvm() {
    unfunction nvm
    # shellcheck source=/dev/null
    \. "$NVM_DIR/nvm.sh"
    nvm "$@"
  }
fi

# anaconda3 / conda（懒加载，防止盖掉 mise Python 与拖慢启动）
for _conda_dir in "$HOME/anaconda3" "$HOME/.ii/programs/anaconda3"; do
  if [[ -x "$_conda_dir/bin/conda" ]]; then
    _DOTF_CONDA_BIN="$_conda_dir/bin/conda"
    conda() {
      unfunction conda
      eval "$("$_DOTF_CONDA_BIN" shell.zsh hook)"
      conda "$@"
    }
    break
  fi
done
unset _conda_dir

# asdf（兼容旧机，置于 mise 之后）
if command -v asdf >/dev/null 2>&1; then
  export ASDF_DATA_DIR="${ASDF_DATA_DIR:-$HOME/.asdf}"
  export PATH="${ASDF_DATA_DIR}/shims:$PATH"
fi

# mise（主运行时管理器：仅挂 shims，不硬编码单版本路径覆盖每目录切换）
if command -v mise >/dev/null 2>&1; then
  export MISE_DATA_DIR="${MISE_DATA_DIR:-$HOME/.local/share/mise}"
  export PATH="${MISE_DATA_DIR}/shims:$PATH"
fi

# rust / cargo
if [[ -e "$HOME/.cargo/env" ]]; then
  source "$HOME/.cargo/env"
elif [[ -d "$HOME/.cargo/bin" ]]; then
  export PATH="$HOME/.cargo/bin:$PATH"
fi

# golang
export GOPATH="${GOPATH:-$HOME/.go}"
export GO111MODULE=on
export GOPROXY="https://goproxy.cn,https://mirrors.aliyun.com/goproxy/,direct"
export GOCACHE="$HOME/.cache/go-build"
export PATH="$GOPATH/bin:$PATH"
