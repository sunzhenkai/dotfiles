#!/usr/bin/env bash
set -euo pipefail

if [ -z "${CODEX_PATH:-}" ]; then
  codex_bin="$(command -v codex || true)"
  if [ -n "$codex_bin" ]; then
    export CODEX_PATH="$codex_bin"
  fi
fi

exec codex-acp "$@"
