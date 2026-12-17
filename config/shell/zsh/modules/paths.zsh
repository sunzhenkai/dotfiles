# =============================================================================
# PATH & Homebrew
# 顺序约定：先加载 Homebrew，再前置用户级目录（~/.local/bin / dotfiles/bin / agent bins），
# 避免 Homebrew 同名包静默覆盖用户级独立二进制。
# =============================================================================

export DEVELOPMENT_ENV=LOCAL

# homebrew — 依次尝试 Apple Silicon / Intel / Linux，命中第一个即停
# （候选与 scripts/lib/common.sh 的 DOTF_BREW_CANDIDATES 保持一致）
for _brew_bin in /opt/homebrew/bin/brew /usr/local/bin/brew /home/linuxbrew/.linuxbrew/bin/brew; do
  if [[ -x "$_brew_bin" ]]; then
    znap eval "brew-${${_brew_bin:h:h}//\//-}" "$_brew_bin shellenv"
    if [[ "$OSTYPE" == darwin* ]]; then
      export DYLD_FALLBACK_LIBRARY_PATH="${HOMEBREW_PREFIX:-${_brew_bin:h:h}}/lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
    fi
    break
  fi
done
unset _brew_bin

# dotfiles (dotf command) — 只把 bin/ 暴露到 PATH，避免仓库根目录污染
if [[ -d "${HOME}/.config/dotfiles/bin" ]]; then
  export PATH="${HOME}/.config/dotfiles/bin:${PATH}"
fi

# personal & agent user-local binaries (priority above Homebrew)
for _user_bin in \
  "${HOME}/.tiup/bin" \
  "${HOME}/.kimi-code/bin" \
  "${HOME}/.grok/bin" \
  "${HOME}/.gemini/antigravity/bin" \
  "${HOME}/.local/bin"; do
  if [[ -d "$_user_bin" ]]; then
    export PATH="${_user_bin}:${PATH}"
  fi
done
unset _user_bin

