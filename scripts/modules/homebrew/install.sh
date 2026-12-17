#!/usr/bin/env bash
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
source "$DOTFILES_ROOT/scripts/lib/common.sh"
source "$DOTFILES_ROOT/scripts/modules/homebrew/lib.sh"
setup_brew_path
if command -v brew >/dev/null 2>&1; then
  if ensure_homebrew_taps && init_homebrew; then
    dotf_result_unchanged "homebrew packages ensured"
    exit 0
  else
    dotf_result_failed "homebrew package sync failed"
    exit 1
  fi
fi
if install_homebrew && ensure_homebrew_taps && init_homebrew; then
  dotf_result_changed "installed homebrew"
else
  dotf_result_failed "homebrew install failed"
fi
