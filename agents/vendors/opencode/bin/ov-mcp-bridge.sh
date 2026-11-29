#!/usr/bin/env bash
# Streamable-HTTP MCP -> stdio bridge for OpenCode (which does not expand ${VAR} in argv).
# Usage: ov-mcp-bridge.sh --url <mcp-http-url> [--var <token-env-var>] [-- <extra supergateway args>]
set -euo pipefail

URL="${OV_MCP_URL:-}"
KEY_VAR="${OV_MCP_KEY_VAR:-OPENVIKING_USER_API_KEY}"

while [ $# -gt 0 ]; do
  case "$1" in
    --url)
      [ $# -ge 2 ] || { echo "[ov-mcp-bridge] missing value for --url" >&2; exit 2; }
      URL="$2"
      shift 2
      ;;
    --var)
      [ $# -ge 2 ] || { echo "[ov-mcp-bridge] missing value for --var" >&2; exit 2; }
      KEY_VAR="$2"
      shift 2
      ;;
    --)
      shift
      break
      ;;
    *)
      break
      ;;
  esac
done

if [ -z "$URL" ]; then
  echo "[ov-mcp-bridge] missing MCP endpoint URL (pass --url or set OV_MCP_URL)" >&2
  exit 1
fi

KEY="$(printenv "$KEY_VAR" 2>/dev/null || true)"
if [ -z "$KEY" ] && command -v senv >/dev/null 2>&1; then
  if command -v timeout >/dev/null 2>&1; then
    KEY="$(timeout 15 senv env get "$KEY_VAR" 2>/dev/null || true)"
  elif command -v gtimeout >/dev/null 2>&1; then
    KEY="$(gtimeout 15 senv env get "$KEY_VAR" 2>/dev/null || true)"
  else
    KEY="$(senv env get "$KEY_VAR" 2>/dev/null || true)"
  fi
fi

if [ -z "$KEY" ]; then
  echo "[ov-mcp-bridge] missing token in \$$KEY_VAR and senv unavailable/expired (run: senv session start)" >&2
  exit 1
fi

exec npx -y supergateway --streamable-http "$URL" \
  --outputTransport stdio \
  --header "Authorization: Bearer ${KEY}" "$@"
