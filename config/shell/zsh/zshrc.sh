# shellcheck shell=bash disable=SC1090,SC1091,SC2168
export ICONFIG_FLAG=1
if command -v nvim >/dev/null 2>&1; then
  export EDITOR="nvim"
elif command -v vim >/dev/null 2>&1; then
  export EDITOR="vim"
fi

# 自动去重 PATH / path，防止 tmux/子 shell/重复 source 无限拼接
# shellcheck disable=SC2034
typeset -U path PATH

# =============================================================================
# Modules
# =============================================================================

_mod_dir="${0:a:h}/modules"

# Plugin manager (znap) 引导（先加载 znap.zsh 供后续 znap eval 使用）
source "$_mod_dir/plugins.zsh"

# oh-my-zsh lib toggle (ENABLE_OMZ=true)
source "$_mod_dir/omz.zsh"

# paths, vi mode, misc, tls, lang, export, kube, ai-git
source "$_mod_dir/paths.zsh"
source "$_mod_dir/vi-mode.zsh"
source "$_mod_dir/misc.zsh"
source "$_mod_dir/tls.zsh"
source "$_mod_dir/lang.zsh"
source "$_mod_dir/export.zsh"
source "$_mod_dir/kube.zsh"
source "$_mod_dir/ai-git.zsh"

# aliases — load after all modules to avoid being overridden
if [[ -f "${0:a:h}/aliases.zsh" ]]; then
  source "${0:a:h}/aliases.zsh"
fi

# =============================================================================
# Prompt (starship)
# =============================================================================
if command -v starship >/dev/null; then
  znap eval starship 'starship init zsh'
fi

[[ -e ~/.envrc ]] && source ~/.envrc

source "$_mod_dir/post.zsh"

# 交互插件按上游顺序最后加载：autosuggestions → syntax-highlighting → history-substring-search
if typeset -f _dotf_load_late_plugins >/dev/null 2>&1; then
  _dotf_load_late_plugins
fi
unset _mod_dir
