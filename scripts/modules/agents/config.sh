#!/usr/bin/env bash
# agents 聚合配置：先保留 registry 安全部署，再执行 agents 聚合 sync（instructions + bridge + openspec）。
set -euo pipefail

# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"
dotf_handler_init

# agents 的 registry config 是指令安装规格快照；聚合 sync 是独立 managed runtime。
# 这里必须始终执行，不能因 registry 目标 unchanged 而短路。
registry_log="$(mktemp)"
set +e
set +o pipefail
dotf_registry_config 2>&1 | tee "$registry_log"
registry_rc=${PIPESTATUS[0]}
set -euo pipefail
if [ "$registry_rc" -ne 0 ]; then
  rm -f "$registry_log"
  dotf_result_failed "agents registry config failed"
  exit 1
fi
registry_changed=0
if grep -q $'^RESULT\tchanged\t' "$registry_log"; then
  registry_changed=1
fi

sync_log="$(mktemp)"
set +e
set +o pipefail
bash "$DOTFILES_ROOT/scripts/modules/agents/sync.sh" "$@" 2>&1 | tee "$sync_log"
sync_rc=${PIPESTATUS[0]}
set -euo pipefail
if [ "$sync_rc" -ne 0 ]; then
  reason="$(grep '^error: agents sync 有阶段失败' "$sync_log" | tail -1 || true)"
  reason="${reason#error: }"
  rm -f "$registry_log" "$sync_log"
  dotf_result_failed "${reason:-agents sync failed}"
  exit 1
fi

if [ "$registry_changed" -eq 1 ] || grep -Eq '^  [+~-] |(^| )changed=[1-9]|: (changed|created|updated|deleted|pruned|chmod) →' "$sync_log"; then
  dotf_result_changed "agents registry config deployed and sync completed"
else
  dotf_result_unchanged "agents registry config and sync are current"
fi
rm -f "$registry_log" "$sync_log"
