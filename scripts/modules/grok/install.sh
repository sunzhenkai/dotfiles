#!/usr/bin/env bash
# shellcheck source=scripts/lib/handler_common.sh
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
# shellcheck source=scripts/lib/common.sh
source "$DOTFILES_ROOT/scripts/lib/common.sh"
# shellcheck source=scripts/modules/grok/lib.sh
source "$DOTFILES_ROOT/scripts/modules/grok/lib.sh"

_grok_ensure_path
if dotf_skip_if_bin "grok"; then
  exit 0
fi
if install_grok_cli; then
  dotf_result_changed "installed grok"
else
  dotf_result_failed "grok install failed"
fi
