# =============================================================================
# znap — Zsh plugin manager
# https://github.com/marlonrichert/zsh-snap
# =============================================================================

_znap_dir=~/.local/share/znap
if [[ ! -r $_znap_dir/znap.zsh ]]; then
  echo "Installing znap..."
  git clone --depth 1 \
    https://github.com/marlonrichert/zsh-snap.git "$_znap_dir"
fi
source "$_znap_dir/znap.zsh"
unset _znap_dir

znap source agkozak/zsh-z

# 延迟到 zshrc.sh 末尾（vi-mode / omz 之后）按上游要求顺序加载：
# zsh-syntax-highlighting 必须在 zsh-history-substring-search 之前。
_dotf_load_late_plugins() {
  znap source zsh-users/zsh-autosuggestions
  znap source zsh-users/zsh-syntax-highlighting
  znap source zsh-users/zsh-history-substring-search

  local k
  for k in '^[[A' '^[OA'; do
    bindkey -M viins "$k" history-substring-search-up
    bindkey -M vicmd "$k" history-substring-search-up
  done
  for k in '^[[B' '^[OB'; do
    bindkey -M viins "$k" history-substring-search-down
    bindkey -M vicmd "$k" history-substring-search-down
  done
  bindkey -M vicmd 'k' history-substring-search-up
  bindkey -M vicmd 'j' history-substring-search-down
}
