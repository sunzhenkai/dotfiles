#!/usr/bin/env bash
# 约定式处理器公共辅助（由 modules/<name>/*.sh source）
# 依赖: DOTFILES_ROOT, DOTF_MODULE；通常已由 runner 注入 result.sh

if ! type dotf_resolve_bin >/dev/null 2>&1; then
  # shellcheck source=/dev/null
  source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/bin_resolve.sh"
fi

dotf_handler_init() {
  : "${DOTFILES_ROOT:?DOTFILES_ROOT required}"
  export SCRIPT_DIR="$DOTFILES_ROOT"
  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/scripts/lib/registry.sh"
  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/scripts/lib/config_safe.sh"
  if ! type dotf_result_changed >/dev/null 2>&1; then
    # shellcheck source=/dev/null
    source "$DOTFILES_ROOT/scripts/lib/result.sh"
  fi
}

# 把存在的目录无重复地前置到 PATH
dotf_prepend_path() {
  local d
  for d in "$@"; do
    if [ -n "$d" ] && [ -d "$d" ]; then
      case ":$PATH:" in
      *":$d:"*) ;;
      *) export PATH="$d:$PATH" ;;
      esac
    fi
  done
}

# 统一 npm 全局包安装（支持镜像回退官方源，并自动执行 mise reshim）
# 用法: dotf_npm_install_global <pkg_spec> [--registry <url>] [--fallback-official]
dotf_npm_install_global() {
  local spec="$1"
  shift
  local registry="" fallback=0
  while [ $# -gt 0 ]; do
    case "$1" in
    --registry)
      shift
      registry="${1:-}"
      ;;
    --fallback-official)
      fallback=1
      ;;
    esac
    shift
  done

  if ! command -v npm >/dev/null 2>&1; then
    echo "✗ 需要 Node.js/npm；请先运行: dotf sdk -i" >&2
    return 1
  fi

  local -a cmd=(npm install -g "$spec")
  if [ -n "$registry" ]; then
    cmd+=(--registry="$registry")
  fi
  if ! "${cmd[@]}"; then
    if [ "$fallback" -eq 1 ] && [ -z "$registry" ]; then
      echo "  当前镜像源失败，回退官方源重试: $spec"
      npm install -g "$spec" --registry=https://registry.npmjs.org || return 1
    else
      return 1
    fi
  fi

  if command -v mise >/dev/null 2>&1; then
    mise reshim >/dev/null 2>&1 || true
  fi
  local prefix
  prefix="$(npm prefix -g 2>/dev/null || true)"
  if [ -n "$prefix" ]; then
    dotf_prepend_path "$prefix/bin"
  fi
  return 0
}

# 若 bin 已在 PATH、~/.local/bin 或指定 extra_dirs 中且真实可执行，返回 unchanged
# 用法: dotf_skip_if_bin <bin_name> [extra_dir...] → 0=应跳过并已 emit，1=继续安装
#
# 注意：仅 [ -x ] / command -v 不够 —— 悬空 symlink（link 存在但 target 缺失）
# 在部分 shell 里会让 [ -x ] 仍为真，导致二进制实际丢失却误报已装。
# 必须解析到真实路径后检查文件存在并可执行。
dotf_skip_if_bin() {
  local bin_name="$1"
  shift
  local d candidate
  local local_path="${HOME}/.local/bin/${bin_name}"

  if [ $# -gt 0 ]; then
    dotf_prepend_path "$@"
  fi
  if dotf_resolve_bin "$bin_name" >/dev/null; then
    dotf_result_unchanged "${bin_name} already installed"
    return 0
  fi
  for d in "${HOME}/.local/bin" "$@"; do
    [ -n "$d" ] || continue
    candidate="${d%/}/${bin_name}"
    if [ -f "$candidate" ] && [ -x "$candidate" ]; then
      dotf_result_unchanged "${bin_name} already installed"
      return 0
    fi
  done
  if [ -f "$local_path" ] && [ -x "$local_path" ]; then
    dotf_result_unchanged "${bin_name} already installed"
    return 0
  fi
  return 1
}

# Registry-driven generic config dispatch. Copy is owned by the Python planner /
# apply path. Merge/render modules must call the same Python API with a pure
# expected-content producer; they fail closed here rather than gaining a direct
# write escape hatch. Symlink remains only for explicitly safe registry entries.
dotf_registry_config() {
  local mod="${1:-${DOTF_MODULE:?}}"
  local strategy src tgt status pythonpath_value
  local -a state_args=()
  if [ -n "${XDG_STATE_HOME:-}" ]; then
    state_args=(--state-home "$XDG_STATE_HOME")
  fi
  if ! modules_has "$mod" config; then
    dotf_result_failed "$mod has no config capability"
    return 1
  fi
  strategy=$(modules_strategy "$mod") || {
    dotf_result_failed "$mod: missing config.strategy"
    return 1
  }
  # 部署阶段可能占掉整个动作的大半时间，先给进度行一个名字（0/0 表示不计格数）。
  printf 'PROGRESS\tdeploy\t0\t0\n'
  case "$strategy" in
  copy | merge | render)
    pythonpath_value="${_DOTF_CORE_PYTHONPATH}"
    if [ -n "${PYTHONPATH:-}" ]; then
      pythonpath_value="${pythonpath_value}:${PYTHONPATH}"
    fi
    errfile=$(mktemp)
    status=$(PYTHONPATH="$pythonpath_value" \
      python3 -m dotf_core.config_handler "$mod" \
      --repo-root "$DOTFILES_ROOT" --home "$HOME" \
      ${state_args[@]+"${state_args[@]}"} --run-id "$DOTF_RUN_ID" 2>"$errfile") || {
      detail=$(tr '\n' ' ' <"$errfile" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      rm -f "$errfile"
      if [ -n "$detail" ]; then
        case "$detail" in
        "config deploy failed: "*) detail="${detail#config deploy failed: }" ;;
        esac
        dotf_result_failed "$mod: $detail"
      fi
      dotf_result_failed "$mod: safe $strategy deployment failed"
      return 1
    }
    note="$(grep -m1 '^warning: ' "$errfile" 2>/dev/null || true)"
    rm -f "$errfile"
    suffix=""
    if [ -n "$note" ]; then
      suffix=" · ${note#warning: }"
    fi
    if [ "$status" = "unchanged" ]; then
      dotf_result_unchanged "$mod already deployed$suffix"
    else
      dotf_result_changed "$mod deployed$suffix"
    fi
    ;;
  symlink)
    src=$(modules_source "$mod") || {
      dotf_result_failed "$mod: missing config.source"
      return 1
    }
    tgt=$(modules_target "$mod") || {
      dotf_result_failed "$mod: missing config.target"
      return 1
    }
    tgt=$(dotf_expand_path "$tgt")
    if ! dotf_ensure_symlink "$src" "$tgt"; then
      dotf_result_failed "$mod: symlink failed"
      return 1
    fi
    if [ "${DOTF_CFG_STATUS:-}" = "unchanged" ]; then
      dotf_result_unchanged "$mod already linked"
    else
      dotf_result_changed "$mod linked"
    fi
    ;;
  *)
    dotf_result_failed "$mod: unsupported config strategy $strategy"
    return 1
    ;;
  esac
}
