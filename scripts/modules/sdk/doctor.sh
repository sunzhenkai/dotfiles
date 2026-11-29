#!/usr/bin/env bash
# sdk L1：校验活跃 node 下 npm 与 agent CLI 在 mise 中的可解析性（由 doctor_run.sh source）

if ! type dotf_resolve_bin >/dev/null 2>&1; then
  # shellcheck source=/dev/null
  source "${DOTFILES_ROOT}/scripts/lib/bin_resolve.sh"
fi
if ! type dotf_doctor_line >/dev/null 2>&1; then
  # shellcheck source=/dev/null
  source "${DOTFILES_ROOT}/scripts/lib/doctor_l0.sh"
fi

_sdk_doctor_l1() {
  local failed=0
  local bin resolved raw
  local -a bins=(npm openspec pi claude codex opencode lark-cli zcode)

  for bin in "${bins[@]}"; do
    if resolved="$(dotf_resolve_bin "$bin")"; then
      dotf_doctor_line pass "sdk-node: '${bin}' 可解析 ($resolved)"
      continue
    fi

    raw="$(command -v "$bin" 2>/dev/null || true)"
    if [ -n "$raw" ] && dotf_is_mise_shim "$raw"; then
      dotf_doctor_line fail "sdk-node: '${bin}' 命中失效 mise shim ($raw)，当前活跃 node 未提供该命令"
      dotf_doctor_tip "运行 dotf sdk -i 迁移旧 node 全局包，或重装对应 CLI"
      failed=1
    elif [ -n "$raw" ]; then
      dotf_doctor_line fail "sdk-node: '${bin}' 不可执行或为悬空链接 ($raw)"
      dotf_doctor_tip "检查 ${raw} 指向目标"
      failed=1
    else
      dotf_doctor_line skip "sdk-node: '${bin}' 未安装"
    fi
  done

  return "$failed"
}

_sdk_doctor_l1
