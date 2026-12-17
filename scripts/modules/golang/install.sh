#!/usr/bin/env bash
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
source "$DOTFILES_ROOT/scripts/lib/common.sh"
source "$DOTFILES_ROOT/scripts/modules/golang/lib.sh"

if ! dotf_resolve_bin go >/dev/null; then
  dotf_result_failed "go not found; install sdk first (dotf sdk -i)"
  exit 1
fi

if [ -d "$HOME/.go/bin" ] && [ -d "$HOME/.go/src" ] && [ -d "$HOME/.go/pkg" ] && [ -d "$HOME/.cache/go-build" ]; then
  dotf_result_unchanged "golang environment already prepared"
  exit 0
fi

if setup_golang; then
  dotf_result_changed "prepared golang directories"
else
  dotf_result_failed "golang setup failed"
fi
