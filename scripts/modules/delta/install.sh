#!/usr/bin/env bash
# 约定式 install — delta
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/common.sh"
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/modules/delta/lib.sh"
if dotf_resolve_bin delta >/dev/null && [ "$(git config --global --get core.pager 2>/dev/null || true)" = "delta" ]; then
  dotf_result_unchanged "delta already installed and configured"
  exit 0
fi
if install_delta; then
  dotf_result_changed "installed/configured delta"
else
  dotf_result_failed "failed to install delta"
fi
