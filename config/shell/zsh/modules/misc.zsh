# =============================================================================
# Locale, pkg-config, vcpkg, Google Cloud SDK
# =============================================================================

# locale（优先 en_US.UTF-8，仅在系统支持或未显式设置时设定，避免精简容器刷 warning）
if [[ -z "${LANG:-}" ]]; then
  export LANG=en_US.UTF-8
fi
if [[ -z "${LC_ALL:-}" ]]; then
  export LC_ALL="$LANG"
fi

# pkg-config — simplified loop (x86_64 + arm64)
if [[ -z "${PKG_CONFIG_PATH:-}" ]]; then
  _pc_paths=(
    /usr/lib/x86_64-linux-gnu/pkgconfig
    /usr/lib/aarch64-linux-gnu/pkgconfig
    /usr/lib64/pkgconfig
    /usr/lib/pkgconfig
    /usr/local/lib/pkgconfig
    /usr/local/share/pkgconfig
  )
  for _p in "${_pc_paths[@]}"; do
    [[ -d "$_p" ]] && PKG_CONFIG_PATH="${_p}${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  done
  if [[ -n "${HOMEBREW_PREFIX:-}" && -d "${HOMEBREW_PREFIX}/lib/pkgconfig" ]]; then
    PKG_CONFIG_PATH="${HOMEBREW_PREFIX}/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
  fi
  export PKG_CONFIG_PATH
  unset _pc_paths _p
fi

# vcpkg
_vcpkg="$HOME/.local/vcpkg"
if [[ -z "${VCPKG_ROOT:-}" && -d "$_vcpkg" ]]; then
  export VCPKG_ROOT="$_vcpkg"
  export PATH="$_vcpkg:$PATH"
fi
unset _vcpkg

# Google Cloud SDK
if [[ -f "${HOME}/google-cloud-sdk/path.zsh.inc" ]]; then
  source "${HOME}/google-cloud-sdk/path.zsh.inc"
fi
if [[ -f "${HOME}/google-cloud-sdk/completion.zsh.inc" ]]; then
  source "${HOME}/google-cloud-sdk/completion.zsh.inc"
fi

# senv（必须带 --if-session 且双引号包裹，避免无会话报错及多行 export 拆词污染）
if command -v senv >/dev/null 2>&1; then
  eval "$(senv env export --if-session)"
fi


