#!/usr/bin/env bash
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
source "$DOTFILES_ROOT/scripts/lib/common.sh"

if dotf_skip_if_bin dws; then
  exit 0
fi

if dotf_npm_install_global dingtalk-workspace-cli --registry https://registry.npmmirror.com; then
  dotf_result_changed "dws installed"
else
  dotf_result_failed "dws install failed"
fi
