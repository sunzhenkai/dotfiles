#!/usr/bin/env bash
# Validate and execute a versioned planner document (Bash 3.2 compatible shim).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DOTFILES_ROOT="$ROOT"
[ -n "${DOTF_HANDLERS_DIR:-}" ] && export DOTF_HANDLERS_DIR
[ -n "${DOTF_REGISTRY_PATH:-}" ] && export DOTF_REGISTRY_PATH
[ -n "${DOTF_PROFILES_PATH:-}" ] && export DOTF_PROFILES_PATH
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

exec python3 -m dotf_core.executor "$@"
