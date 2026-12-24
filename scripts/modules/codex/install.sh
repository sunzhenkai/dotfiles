#!/usr/bin/env bash
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init
source "$DOTFILES_ROOT/scripts/lib/common.sh"
source "$DOTFILES_ROOT/scripts/modules/codex/lib.sh"

need_cli=0
need_acp=0
if ! dotf_resolve_bin "codex" >/dev/null; then
  need_cli=1
fi
if ! dotf_resolve_bin "codex-acp" >/dev/null; then
  need_acp=1
fi

if [ "$need_cli" -eq 0 ] && [ "$need_acp" -eq 0 ]; then
  dotf_result_unchanged "codex and codex-acp already installed"
  exit 0
fi

installed=()
if [ "$need_cli" -eq 1 ]; then
  if ! install_codex_cli; then
    dotf_result_failed "codex install failed"
    exit 1
  fi
  installed+=("codex")
fi

if [ "$need_acp" -eq 1 ]; then
  if ! install_codex_acp; then
    dotf_result_failed "codex-acp install failed"
    exit 1
  fi
  installed+=("codex-acp")
fi

dotf_result_changed "installed ${installed[*]}"
