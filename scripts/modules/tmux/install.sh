#!/usr/bin/env bash
# tmux binary + clipboard dependencies belong to install, not config deployment.
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/common.sh"

changed=0
if ! dotf_resolve_bin tmux >/dev/null; then
  brew_bin=""
  if brew_bin="$(dotf_brew_bin 2>/dev/null)"; then
    "$brew_bin" install tmux || { dotf_result_failed "tmux brew install failed"; exit 1; }
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get install -y tmux || { dotf_result_failed "tmux apt install failed"; exit 1; }
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --needed --noconfirm tmux || { dotf_result_failed "tmux pacman install failed"; exit 1; }
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y tmux || { dotf_result_failed "tmux dnf install failed"; exit 1; }
  elif command -v yum >/dev/null 2>&1; then
    sudo yum install -y tmux || { dotf_result_failed "tmux yum install failed"; exit 1; }
  else
    dotf_result_failed "tmux not installed and no supported package manager found"
    exit 1
  fi
  changed=1
fi

if ! has_clipboard_tool; then
  if install_tmux_clipboard_deps; then
    changed=1
  else
    dotf_result_failed "tmux clipboard dependency install failed"
    exit 1
  fi
fi

if [ "$changed" -eq 1 ]; then
  dotf_result_changed "tmux and clipboard dependencies installed"
else
  dotf_result_unchanged "tmux and clipboard dependencies already available"
fi
