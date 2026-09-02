#!/bin/bash
# dotfiles 配置安装脚本（兼容 Bash 3.2+）
set -e

DOTFILES_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TIMESTAMP=$(date +%s)
BACKUP_DIR="$HOME/.config/backups"
export DOTFILES_ROOT
export DOTF_BACKUP_DIR="$BACKUP_DIR"

# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/modules.sh"
# shellcheck source=/dev/null
source "$DOTFILES_ROOT/scripts/lib/config_safe.sh"

# ============================================================
# 配置映射 — 真相源为 modules.yaml（经 modules.sh）
# ============================================================

# 获取配置定义 "source:target"，未知名称返回非零
get_config_def() {
  local name="$1" source target
  modules_exists "$name" || return 1
  modules_has "$name" config || return 1
  source=$(modules_source "$name") || return 1
  target=$(modules_target "$name") || return 1
  echo "${source}:${target}"
}

get_config_desc() {
  modules_desc "$1" 2>/dev/null || echo "$1"
}

# 获取所有配置名（空格分隔）；传 --filter-os 时按当前 OS 过滤
get_all_config_names() {
  if [[ "${1:-}" == "--filter-os" ]]; then
    _modules_py names --capability config --filter-os
  else
    modules_names config
  fi
}

# ============================================================
# 备份与安装
# ============================================================

backup_to() {
  local src="$1"
  local dest
  dest=$(dotf_backup_to "$src")
  echo "已备份 $(basename "$src") 到 $dest"
}

# 创建 symlink（带备份），source 为仓库内相对路径，target 为绝对路径。
link_file() {
  local source="$1"
  local target="$2"
  dotf_ensure_symlink "$source" "$target"
}

install_config() {
  local name="$1"
  local def
  def=$(get_config_def "$name") || {
    echo "未知配置: $name"
    echo "可用配置: $(get_all_config_names)"
    return 1
  }

  IFS=':' read -r source target <<<"$def"
  target=$(dotf_expand_path "$target")
  if ! dotf_ensure_symlink "$source" "$target"; then
    return 1
  fi
  if [ "${DOTF_CFG_STATUS:-}" = "unchanged" ]; then
    echo "已安装: $name"
  else
    echo "已安装: $name"
  fi
}

# ============================================================
# 特殊配置
# ============================================================

# 特殊配置：zsh
install_zsh() {
  install_config "zsh"
  if [ -e ~/.zshrc ]; then
    # 内容相同则跳过
    if diff -q "$DOTFILES_ROOT/config/shell/zsh/zshrc" ~/.zshrc >/dev/null 2>&1; then
      echo "~/.zshrc 已是最新"
      return
    fi
    mv ~/.zshrc ~/.zshrc-$TIMESTAMP
  fi
  cp "$DOTFILES_ROOT/config/shell/zsh/zshrc" ~/.zshrc
  echo "已安装: ~/.zshrc"
}

# 统一 agents sync（skills + MCP/env；可传 --skills-only/--env-only/--profile）
# 诊断请用: dotf agents -d
sync_agents() {
  "$DOTFILES_ROOT/scripts/agents/sync.sh" "$@"
}

install_agents() {
  # 用法: install_agents [tool|all] [--profile ... --skills-only ...]
  # 无 tool 时默认 all；显式 tool 名启用过滤同步
  local tool="all"
  if [ $# -gt 0 ] && [[ "$1" != --* ]]; then
    tool="$1"
    shift
  fi
  # modules.yaml 中 agents 模块声明了 config target；统一 sync 入口补建该软链，
  # 避免 dotf status 报「目标不存在」。
  dotf_ensure_symlink "agents" "$HOME/.local/share/dotfiles-agents"
  sync_agents "$tool" "$@"
}

# 特殊配置：claude（settings / .claude.json；MCP/skills 走统一 agents sync）
install_claude() {
  local claude_dir="$HOME/.claude"
  if [ ! -d "$claude_dir" ]; then
    mkdir -p "$claude_dir"
  fi

  if [ -z "${ZHIPU_API_KEY:-}" ]; then
    echo "⚠️  警告: ZHIPU_API_KEY 环境变量未设置"
    echo "请在 ~/.envrc 或 shell 配置中设置后再运行安装脚本"
  fi

  local settings_target="$claude_dir/settings.json"
  local settings_template="$DOTFILES_ROOT/agents/vendors/claude/settings.json"

  if [ -e "$settings_target" ]; then
    mv "$settings_target" "$settings_target-$TIMESTAMP"
  fi

  if [ -n "${ZHIPU_API_KEY:-}" ]; then
    sed "s|\${ZHIPU_API_KEY}|${ZHIPU_API_KEY}|g" "$settings_template" >"$settings_target"
    echo "已安装: settings.json (已使用 ZHIPU_API_KEY)"
  else
    cp "$settings_template" "$settings_target"
    echo "已安装: settings.json (请手动设置 ZHIPU_API_KEY)"
  fi

  local claude_json_target="$HOME/.claude.json"
  local claude_json_source="$DOTFILES_ROOT/agents/vendors/claude/.claude.json"

  if [ ! -f "$claude_json_source" ]; then
    echo "⚠️  跳过 ~/.claude.json symlink: dotfiles 中不存在 $claude_json_source"
  elif [ -L "$claude_json_target" ]; then
    local current_link
    current_link=$(readlink -f "$claude_json_target" 2>/dev/null || readlink "$claude_json_target")
    local expected_abs
    expected_abs=$(readlink -f "$claude_json_source" 2>/dev/null || echo "$claude_json_source")
    if [ "$current_link" = "$expected_abs" ]; then
      echo "已安装: .claude.json"
    else
      if [ -e "$claude_json_target" ]; then
        mkdir -p "$BACKUP_DIR"
        mv "$claude_json_target" "$BACKUP_DIR/.claude.json-${TIMESTAMP}"
        echo "已备份 .claude.json 到 $BACKUP_DIR/.claude.json-${TIMESTAMP}"
      fi
      ln -sf "$claude_json_source" "$claude_json_target"
      echo "已安装: .claude.json"
    fi
  else
    if [ -e "$claude_json_target" ]; then
      mkdir -p "$BACKUP_DIR"
      mv "$claude_json_target" "$BACKUP_DIR/.claude.json-${TIMESTAMP}"
      echo "已备份 .claude.json 到 $BACKUP_DIR/.claude.json-${TIMESTAMP}"
    fi
    ln -s "$claude_json_source" "$claude_json_target"
    echo "已安装: .claude.json"
  fi

  # 共享 skills/MCP 同步由 `dotf agents -c` 显式触发，单工具 config 不隐式 sync

  if [ -n "${SUDO_USER:-}" ] && [ "$(id -u)" -eq 0 ]; then
    local claude_state="$HOME/.claude.json"
    chown -R "$SUDO_USER:" "$claude_dir" 2>/dev/null || true
    chown "$SUDO_USER:" "$claude_state" 2>/dev/null || true
    echo "已为 \$SUDO_USER 调整 ~/.claude 和 ~/.claude.json 的所有者"
  fi
}

# 特殊配置：codex（自定义 provider，无需 OpenAI 登录）
#
# ~/.codex/config.toml 不再使用软链，而是由「仓库 base + 可选 profile overlay
# + 本地 local」合并生成的真实文件。原因：codex 会把 [projects."<path>"] 自动
# 写进该文件，软链会穿透污染仓库。projects 维护在
# agents/vendors/codex/config.local.toml（gitignore），安装时合并。
#
# 注意：每次安装都用 base (+ profile) + local 重新覆盖 ~/.codex/config.toml。
#       信任不会自动回抽——需手动把对应 [projects."<path>"] 块加入 local 后重跑。
#
# 默认 provider 由 DOTF_CODEX_PROFILE / ~/.codex/.dotf-profile 决定（未指定则
# 沿用 base 里的 MiniMax）。dotf codex -f/--profile 写入 ~/.codex/.dotf-profile。
_codex_vendor_dir() {
  printf '%s\n' "$DOTFILES_ROOT/agents/vendors/codex"
}

_codex_merge_py() {
  printf '%s\n' "$DOTFILES_ROOT/scripts/modules/codex/merge_config.py"
}

_codex_profile_env_key() {
  case "$1" in
  minimax) printf '%s\n' "MINIMAX_API_KEY" ;;
  company) printf '%s\n' "COMPANY_API_KEY" ;;
  company) printf '%s\n' "COMPANY_API_KEY" ;;
  kimi) printf '%s\n' "KIMI_API_KEY" ;;
  zhipu) printf '%s\n' "ZHIPU_API_KEY" ;;
  scnet) printf '%s\n' "SCNET_API_KEY" ;;
  *) printf '%s\n' "" ;;
  esac
}

# 当前环境没有时，从 senv 补进本进程（不打印值）。
# company 的地址/密钥约定在 company 组；get 默认组是 default，所以要带 group:key。
_codex_resolve_senv_var() {
  local var="$1"
  if [ -n "${!var:-}" ]; then
    return 0
  fi
  command -v senv >/dev/null 2>&1 || return 0
  local value=""
  local group
  for group in company ai default; do
    value="$(senv env get "${group}:${var}" 2>/dev/null || true)"
    if [ -n "$value" ]; then
      export "${var}=${value}"
      return 0
    fi
  done
}

_codex_warn_missing_key() {
  local profile="$1"
  local key
  key="$(_codex_profile_env_key "$profile")"
  [ -n "$key" ] || return 0
  if [ -z "${!key:-}" ]; then
    echo "⚠️  警告: ${key} 环境变量未设置（当前 Codex profile: ${profile}）"
    if [ "$profile" = "company" ]; then
      echo "请在 senv company 组设置 COMPANY_API_KEY / COMPANY_BASE_URL 后再运行 Codex"
    else
      echo "请在 senv ai 组或 shell 中设置后再运行 Codex"
    fi
    echo "（本配置使用自定义 provider，无需 codex login / OPENAI_API_KEY）"
    if [ "$profile" = "scnet" ] && [ -n "${SCNET_TOKEN_PLAN_API_KEY:-}" ]; then
      echo "提示: 检测到 SCNET_TOKEN_PLAN_API_KEY；本仓库 env_key 为 SCNET_API_KEY，可 export SCNET_API_KEY=\"\$SCNET_TOKEN_PLAN_API_KEY\""
    fi
  fi
  if [ "$profile" = "company" ] && [ -z "${COMPANY_BASE_URL:-}" ]; then
    echo "⚠️  警告: COMPANY_BASE_URL 未设置（senv company 组）；company provider 的 base_url 无法展开"
  fi
}

install_codex() {
  local vendor
  vendor="$(_codex_vendor_dir)"
  local merge_py
  merge_py="$(_codex_merge_py)"
  local requested="${DOTF_CODEX_PROFILE:-}"
  local persist=0
  if [ -n "$requested" ]; then
    persist=1
  fi

  local active_file="$HOME/.codex/.dotf-profile"
  if [ -z "$requested" ] && [ -f "$active_file" ]; then
    requested="$(tr -d '[:space:]' <"$active_file")"
  fi

  local profile_file=""
  local profile_name=""
  if [ -n "$requested" ]; then
    local resolved
    resolved="$(python3 "$merge_py" --vendor-dir "$vendor" --resolve "$requested")" || return 1
    profile_name="$(printf '%s\n' "$resolved" | sed -n '1p')"
    profile_file="$(printf '%s\n' "$resolved" | sed -n '2p')"
  fi

  _codex_resolve_senv_var COMPANY_BASE_URL
  _codex_resolve_senv_var COMPANY_API_KEY

  if [ -n "$profile_name" ]; then
    _codex_warn_missing_key "$profile_name"
  else
    _codex_warn_missing_key "minimax"
  fi

  mkdir -p "$HOME/.codex"

  local base="$vendor/config.toml"
  local local_cfg="$vendor/config.local.toml"
  local target="$HOME/.codex/config.toml"

  # 旧机制遗留：target 若是软链则移除，改用合并生成
  [ -L "$target" ] && rm "$target" && echo "已移除旧的 config.toml 软链"

  local -a merge_args=(--base "$base" --output "$target")
  if [ -n "$profile_file" ]; then
    merge_args+=(--profile "$profile_file")
  fi
  if [ -f "$local_cfg" ]; then
    merge_args+=(--local "$local_cfg")
  fi
  python3 "$merge_py" "${merge_args[@]}"
  if [ -n "$profile_name" ]; then
    echo "已安装: ~/.codex/config.toml（base + profile=${profile_name} + local 合并生成）"
  else
    echo "已安装: ~/.codex/config.toml（base + local 合并生成）"
  fi

  if [ "$persist" -eq 1 ] && [ -n "$profile_name" ]; then
    printf '%s\n' "$profile_name" >"$HOME/.codex/.dotf-profile"
    echo "已记录默认 Codex profile: $profile_name"
  fi

  # 模型能力目录（model catalog，只读，仍用软链）
  mkdir -p "$HOME/.codex/model-catalogs"
  local c
  for c in "$vendor"/model-catalogs/*.json; do
    [ -f "$c" ] || continue
    link_file "agents/vendors/codex/model-catalogs/$(basename "$c")" "$HOME/.codex/model-catalogs/$(basename "$c")"
    echo "已安装: ~/.codex/model-catalogs/$(basename "$c")"
  done

  # profile 层（codex 0.134+ 独立文件机制，只读，用软链）
  # 如 company.config.toml → codex --profile company
  local p
  for p in "$vendor"/*.config.toml; do
    [ -f "$p" ] || continue
    link_file "agents/vendors/codex/$(basename "$p")" "$HOME/.codex/$(basename "$p")"
    echo "已安装: ~/.codex/$(basename "$p")"
  done
  # skills/MCP：dotf agents -c [--tool codex] 或 sync.sh codex
}

# 特殊配置：tmux（依赖 submodule tpm；补装 tmux-yank 剪贴板工具）
install_tmux() {
  git -C "$DOTFILES_ROOT" submodule update --init config/multiplexers/tmux/3rd/tpm
  install_config "tmux"

  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/scripts/tools/common.sh"
  install_tmux_clipboard_deps || true
}

# 特殊配置：cursor（MCP + skills 由统一 agents sync）
install_cursor() {
  if [ -z "${ZHIPU_API_KEY:-}" ]; then
    echo "⚠️  警告: ZHIPU_API_KEY 环境变量未设置"
    echo "请在 ~/.envrc 或 shell 配置中设置后再运行安装脚本"
  fi

  mkdir -p "$HOME/.cursor"
  echo "Cursor vendor 目录已就绪；共享 sync 请运行: dotf agents -c"
}

# 特殊配置：kiro
# MCP → ~/.kiro/settings/mcp.json；skills/commands → ~/.kiro/skills
install_kiro_config() {
  if [ -z "${ZHIPU_API_KEY:-}" ]; then
    echo "⚠️  警告: ZHIPU_API_KEY 环境变量未设置"
    echo "请在 ~/.envrc 或 shell 配置中设置后再运行安装脚本"
  fi

  mkdir -p "$HOME/.kiro/skills" "$HOME/.kiro/prompts" "$HOME/.kiro/settings"
  echo "Kiro 目录已就绪（~/.kiro/{skills,prompts,settings}）"
  echo "skills/MCP：dotf agents -c --tool kiro 或 sync.sh kiro"
}

# 特殊配置：qoder
# ~/.qoder-cn/settings.json 可能含本机 trustedDirectories / MCP；已存在则不覆盖。
install_qoder_config() {
  local source="$DOTFILES_ROOT/agents/vendors/qoder/settings.json"
  local target="$HOME/.qoder-cn/settings.json"

  mkdir -p "$HOME/.qoder-cn"

  if [ -e "$target" ] || [ -L "$target" ]; then
    echo "已存在: ~/.qoder-cn/settings.json（跳过覆盖，避免丢失本机状态）"
  else
    cp "$source" "$target"
    echo "已安装: ~/.qoder-cn/settings.json 骨架"
  fi
  echo "skills/MCP：dotf agents -c --tool qoder 或 sync.sh qoder"
}

# 特殊配置：codebuddy-code（opt-in）
# MCP/skills 走统一 agents sync，此处只确保目录就绪。
install_codebuddy_code_config() {
  mkdir -p "$HOME/.codebuddy"
  echo "CodeBuddy 目录已就绪；共享 sync 请运行: dotf agents -c --tool codebuddy-code"
}

# 特殊配置：zcode
# ~/.zcode/cli/config.json 可能含本机 model/provider/MCP；目录就绪即可，MCP 走统一 sync。
install_zcode_config() {
  mkdir -p "$HOME/.zcode/skills" "$HOME/.zcode/commands" "$HOME/.zcode/cli"
  echo "ZCode 目录已就绪（~/.zcode/{skills,commands,cli}）"
  echo "skills/MCP：dotf agents -c --tool zcode 或 sync.sh zcode"

  # 注入 zcode MCP 依赖的环境变量到 launchctl GUI 域。
  # ZCode 是 GUI 应用，进程继承的是 GUI launchd 域的环境变量（~/.zshrc 注入的
  # ZHIPU_API_KEY 等不会自动出现在 GUI 进程里）。
  # MCP 同步会把 ${ZHIPU_API_KEY} 展开进 ~/.zcode/cli/config.json；
  # launchctl 仍注入一份，供 ZCode 自身或其它仍读环境变量的路径使用。
  install_zcode_mcp_env
}

# ZCode MCP 需要的环境变量：注入到 launchctl GUI 域（domain gui/$uid）。
# 仅注入 zcode 实际依赖的变量（ZHIPU_API_KEY；Z_AI_API_KEY 是兼容手动
# export 的同名变量），避免把不相关的敏感 secret 推到 GUI 域。
# 本机 MCP 鉴权以 sync 展开进 ~/.zcode/cli/config.json 为准。
install_zcode_mcp_env() {
  local var value injected=0 skipped=0
  for var in ZHIPU_API_KEY Z_AI_API_KEY; do
    # 1) 优先从当前 shell 取
    value="$(eval "printf '%s' \"\${$var:-}\"")"
    # 2) 兜底从 senv 取
    if [ -z "$value" ] && command -v senv >/dev/null 2>&1; then
      value="$(senv env get "$var" 2>/dev/null || true)"
    fi
    if [ -z "$value" ]; then
      echo "  ⚠️  跳过 $var（未在当前环境或 senv 中找到）"
      skipped=$((skipped + 1))
      continue
    fi
    if launchctl setenv "$var" "$value" 2>/dev/null; then
      echo "  ✓ launchctl setenv $var (前 8 字符: ${value:0:8}...)"
      injected=$((injected + 1))
    else
      echo "  ✗ launchctl setenv $var 失败"
    fi
  done
  if [ "$injected" -gt 0 ]; then
    echo "  → 重启 ZCode 桌面端让新值生效"
  fi
}

# 特殊配置：minimax
# ~/.mmx/config.json 存 OAuth/API key 凭证（mmx auth login 生成），绝不能覆盖；只确保目录就绪。
install_minimax_config() {
  mkdir -p "${MMX_CONFIG_DIR:-$HOME/.mmx}"
  echo "MiniMax 目录已就绪（~/.mmx）；凭证请用 mmx auth login 生成，dotfiles 不管理 config.json"
}

# 特殊配置：ocr（Open Code Review）
# ~/.opencodereview/config.json 可能含本机会话/api_key；合并仓库托管默认，不写 API Key。
# 鉴权走环境变量 MINIMAX_API_KEY（内置 provider minimax-cn 的回退）。
# 优先走 `ocr config set`（官方会写好 providers.<name> 段）；无二进制时回退 JSON 合并。
install_ocr_config() {
  local src="$DOTFILES_ROOT/config/tools/ocr/config.json"
  local tgt="$HOME/.opencodereview/config.json"

  if [ ! -f "$src" ]; then
    echo "✗ 缺少仓库模板: $src"
    return 1
  fi

  mkdir -p "$HOME/.opencodereview"

  # npm 全局 bin 可能尚未进当前 PATH
  local npm_bin
  npm_bin="$(npm prefix -g 2>/dev/null || true)"
  if [ -n "$npm_bin" ] && [ -d "$npm_bin/bin" ] && [[ ":$PATH:" != *":$npm_bin/bin:"* ]]; then
    export PATH="$npm_bin/bin:$PATH"
  fi

  if command -v ocr >/dev/null 2>&1; then
    ocr config set provider minimax-cn
    ocr config set model MiniMax-M3
    ocr config set language 中文
    echo "已通过 ocr config set 对齐: provider=minimax-cn model=MiniMax-M3 language=中文"
  else
    python3 - "$src" "$tgt" <<'PY'
import json, sys
from pathlib import Path

src_path, tgt_path = Path(sys.argv[1]), Path(sys.argv[2])
src = json.loads(src_path.read_text(encoding="utf-8"))
tgt = {}
if tgt_path.exists():
    try:
        tgt = json.loads(tgt_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        tgt = {}
    if not isinstance(tgt, dict):
        tgt = {}

changed = []
for key in ("provider", "model", "language"):
    if key in src and tgt.get(key) != src[key]:
        tgt[key] = src[key]
        changed.append(key)

# providers.minimax-cn.model（保留同段已有 api_key 等字段）
src_providers = src.get("providers") if isinstance(src.get("providers"), dict) else {}
tgt_providers = tgt.get("providers") if isinstance(tgt.get("providers"), dict) else {}
for pname, pcfg in src_providers.items():
    if not isinstance(pcfg, dict):
        continue
    cur = tgt_providers.get(pname) if isinstance(tgt_providers.get(pname), dict) else {}
    merged = dict(cur)
    for k, v in pcfg.items():
        if merged.get(k) != v:
            merged[k] = v
            changed.append(f"providers.{pname}.{k}")
    tgt_providers[pname] = merged
tgt["providers"] = tgt_providers

tgt_path.write_text(json.dumps(tgt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
if changed:
    print(f"已更新: ~/.opencodereview/config.json（托管键: {', '.join(changed)}）")
else:
    print("已存在: ~/.opencodereview/config.json（托管键已对齐）")
print("提示: ocr 未在 PATH 中，已用模板合并；装好后可再跑: dotf ocr -c")
PY
  fi

  if [ -z "${MINIMAX_API_KEY:-}" ]; then
    echo "⚠️  未检测到 MINIMAX_API_KEY；provider minimax-cn 鉴权会失败"
    echo "   国内站约定：export MINIMAX_API_KEY=...（与 Codex 同源）"
  fi
  echo "提示: ocr llm test 可验证连通性；勿改用海外 provider minimax（需 MINIMAX_GLOBAL_API_KEY）"
}

# 特殊配置：opencode
# 不再整目录软链 vendors → ~/.config/opencode（skills/MCP 写穿会污染仓库）。
# 与 kiro/cursor 一致：home 真实目录 + 从 vendor 安装手写配置；skills/MCP 走 sync。
# provider 全量写入；dotf opencode -f 只改默认 model（记在 ~/.config/opencode/.dotf-profile）。
_opencode_merge_py() {
  printf '%s\n' "$DOTFILES_ROOT/scripts/modules/opencode/merge_config.py"
}

_opencode_warn_missing_key() {
  local profile="$1"
  local key
  while IFS= read -r key; do
    [ -n "$key" ] || continue
    if [ -z "${!key:-}" ]; then
      echo "⚠️  警告: ${key} 环境变量未设置（当前 OpenCode provider: ${profile}）"
      if [ "$profile" = "company" ]; then
        echo "请在 senv company 组设置 COMPANY_API_KEY / COMPANY_BASE_URL；OpenCode 运行时读 {env:VAR}"
      else
        echo "请在 senv ai 组或 shell 中设置后再运行 OpenCode"
      fi
    fi
  done < <(python3 -c "
import sys
sys.path.insert(0, '$DOTFILES_ROOT/scripts/modules/opencode')
from merge_config import profile_env_keys
print('\\n'.join(profile_env_keys(sys.argv[1])))
" "$profile")
}

_install_opencode_json() {
  local vendor="$1"
  local target="$2"
  local merge_py
  merge_py="$(_opencode_merge_py)"
  local requested="${DOTF_OPENCODE_PROFILE:-}"
  local persist=0
  if [ -n "$requested" ]; then
    persist=1
  fi

  local active_file="$target/.dotf-profile"
  if [ -z "$requested" ] && [ -f "$active_file" ]; then
    requested="$(tr -d '[:space:]' <"$active_file")"
  fi

  local profile_name=""
  if [ -n "$requested" ]; then
    local resolved
    resolved="$(python3 "$merge_py" --resolve "$requested")" || return 1
    profile_name="$(printf '%s\n' "$resolved" | sed -n '1p')"
    _opencode_warn_missing_key "$profile_name"
  else
    _opencode_warn_missing_key "minimax"
  fi

  local -a merge_args=(--vendor "$vendor/opencode.json" --target "$target/opencode.json")
  if [ -n "$profile_name" ]; then
    merge_args+=(--profile "$profile_name")
  fi
  if [ "$persist" -eq 1 ] && [ -n "$profile_name" ]; then
    merge_args+=(--persist-file "$active_file")
  fi
  python3 "$merge_py" "${merge_args[@]}"
  if [ -n "$profile_name" ]; then
    echo "已安装: ~/.config/opencode/opencode.json（providers + model=${profile_name}）"
  else
    echo "已安装: ~/.config/opencode/opencode.json（托管 providers，保留本地 model/mcp）"
  fi
  if [ "$persist" -eq 1 ] && [ -n "$profile_name" ]; then
    echo "已记录默认 OpenCode provider: $profile_name"
  fi
}

install_opencode_config() {
  local vendor="$DOTFILES_ROOT/agents/vendors/opencode"
  local target="$HOME/.config/opencode"

  if [ ! -d "$vendor" ]; then
    echo "✗ 缺少仓库模板: $vendor"
    return 1
  fi

  # 拆掉整目录软链（只删 link，不动 vendor）
  if [ -L "$target" ]; then
    local link_dest
    link_dest=$(readlink -f "$target" 2>/dev/null || readlink "$target")
    rm "$target"
    echo "已移除整目录软链: ~/.config/opencode → ${link_dest:-?}"
  elif [ -e "$target" ] && [ ! -d "$target" ]; then
    mkdir -p "$BACKUP_DIR"
    mv "$target" "$BACKUP_DIR/opencode-${TIMESTAMP}"
    echo "已备份非目录目标到 $BACKUP_DIR/opencode-${TIMESTAMP}"
  fi

  mkdir -p "$target/skills" "$target/commands" "$target/agents"

  # 手写人格 / 插件清单：每次从 vendor 刷新
  if [ -d "$vendor/agents" ]; then
    cp -a "$vendor/agents/." "$target/agents/"
    echo "已安装: ~/.config/opencode/agents/"
  fi
  if [ -f "$vendor/plugins.json" ]; then
    cp "$vendor/plugins.json" "$target/plugins.json"
    echo "已安装: ~/.config/opencode/plugins.json"
  fi
  if [ -f "$vendor/package.json" ]; then
    cp "$vendor/package.json" "$target/package.json"
    echo "已安装: ~/.config/opencode/package.json"
  fi

  # opencode.json：托管 provider + 可选默认 model；不碰 mcp（由 agents sync 合并）
  if [ ! -f "$vendor/opencode.json" ]; then
    echo "✗ 缺少仓库骨架 agents/vendors/opencode/opencode.json"
    return 1
  fi
  _install_opencode_json "$vendor" "$target"

  # 插件依赖：home 下无 node_modules 时安装（优先复用 vendor 已有目录）
  if [ ! -d "$target/node_modules" ]; then
    if [ -d "$vendor/node_modules" ]; then
      cp -a "$vendor/node_modules" "$target/node_modules"
      echo "已复制: ~/.config/opencode/node_modules（来自 vendor）"
    elif [ -f "$target/package.json" ] && command -v npm >/dev/null 2>&1; then
      (cd "$target" && npm install --omit=dev) || echo "⚠️  npm install 失败，请稍后在 ~/.config/opencode 手动安装"
    fi
  fi

  echo "OpenCode 目录已就绪（~/.config/opencode 真实目录）"
  echo "skills/MCP：dotf agents -c --tool opencode 或 sync.sh opencode"
}

# 兼容旧入口名（modules/opencode/config.sh、部分脚本仍可能调用）
install_opencode() {
  install_opencode_config
}

# 特殊配置：kimi-code
# ~/.kimi-code/config.toml 用复制而非软链：/login 会写入 oauth/凭证相关字段，
# 软链会穿透污染仓库；已存在的配置也不覆盖，避免抹掉登录状态。
install_kimi_code_config() {
  local source="$DOTFILES_ROOT/agents/vendors/kimi-code/config.toml"
  local target="$HOME/.kimi-code/config.toml"

  mkdir -p "$HOME/.kimi-code"

  if [ -e "$target" ] || [ -L "$target" ]; then
    echo "已存在: ~/.kimi-code/config.toml（跳过覆盖，避免丢失 /login 凭证）"
    echo "如需重置，请先备份并删除该文件后重新运行: dotf kimi-code -c"
  else
    cp "$source" "$target"
    echo "已安装: ~/.kimi-code/config.toml"
    echo "提示: 启动 kimi 后执行 /login 完成鉴权"
  fi
  # skills/MCP：dotf agents -c 或 sync.sh kimi-code
}

# 特殊配置：pi
# ~/.pi/agent/settings.json、auth.json 用文件而非软链：/settings、/login 会写入本地状态。
# settings：合并仓库托管键，保留本地 packages/theme 等。
# auth：仅在缺失对应条目时写入 env 引用（不落真实密钥）：
#   minimax-cn → $MINIMAX_API_KEY；kimi-coding → $KIMI_API_KEY
install_pi_config() {
  local settings_src="$DOTFILES_ROOT/agents/vendors/pi/settings.json"
  local settings_tgt="$HOME/.pi/agent/settings.json"
  local auth_tgt="$HOME/.pi/agent/auth.json"

  mkdir -p "$HOME/.pi/agent"

  if [ ! -f "$settings_src" ]; then
    echo "✗ 缺少仓库模板: $settings_src"
    return 1
  fi

  python3 - "$settings_src" "$settings_tgt" <<'PY'
import json, sys
from pathlib import Path

src_path, tgt_path = Path(sys.argv[1]), Path(sys.argv[2])
# 仓库托管键：可跨机器复用的默认行为；不覆盖本地专属状态键。
managed = {
    "enableSkillCommands",
    "quietStartup",
    "enableInstallTelemetry",
    "defaultProvider",
    "defaultModel",
    "enabledModels",
}
src = json.loads(src_path.read_text(encoding="utf-8"))
tgt = {}
if tgt_path.exists():
    try:
        tgt = json.loads(tgt_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        tgt = {}
    if not isinstance(tgt, dict):
        tgt = {}

changed = []
for key in managed:
    if key not in src:
        continue
    if tgt.get(key) != src[key]:
        tgt[key] = src[key]
        changed.append(key)

tgt_path.write_text(json.dumps(tgt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
if changed:
    print(f"已更新: ~/.pi/agent/settings.json（托管键: {', '.join(changed)}）")
else:
    print("已存在: ~/.pi/agent/settings.json（托管键已对齐）")
PY

  # auth.json：缺省写入 env 引用；已有条目则保留（不覆盖 /login 写入的密钥）
  python3 - "$auth_tgt" <<'PY'
import json, sys
from pathlib import Path

auth_path = Path(sys.argv[1])
data = {}
if auth_path.exists():
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}

# provider → env 引用；仅在缺失或无效条目时补齐
defaults = {
    "minimax-cn": "$MINIMAX_API_KEY",
    "kimi-coding": "$KIMI_API_KEY",
}
written = []
kept = []
for provider, key_ref in defaults.items():
    entry = data.get(provider)
    if isinstance(entry, dict) and entry.get("type") and entry.get("key"):
        kept.append(provider)
        continue
    data[provider] = {"type": "api_key", "key": key_ref}
    written.append(f'{provider}.key = "{key_ref}"')

if written:
    auth_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    auth_path.chmod(0o600)
    print(f"已写入: ~/.pi/agent/auth.json（{'; '.join(written)}）")
if kept:
    print(f"已存在: ~/.pi/agent/auth.json（保留 {', '.join(kept)}）")
PY

  if [ -z "${MINIMAX_API_KEY:-}" ] && [ -z "${MINIMAX_CN_API_KEY:-}" ]; then
    echo "⚠️  未检测到 MINIMAX_API_KEY / MINIMAX_CN_API_KEY；默认 provider minimax-cn 鉴权会失败"
    echo "   国内站约定：export MINIMAX_API_KEY=...（与 Codex 同源），auth 会展开 \$MINIMAX_API_KEY"
  fi
  if [ -z "${KIMI_API_KEY:-}" ]; then
    echo "提示: 未检测到 KIMI_API_KEY；切换到 kimi-coding 前请 export KIMI_API_KEY=..."
  fi
  if [ -n "${AWS_ACCESS_KEY_ID:-}" ] || [ -n "${AWS_SECRET_ACCESS_KEY:-}" ]; then
    echo "提示: 环境中有 AWS_*；已固定 defaultProvider=minimax-cn，避免 Pi 误选 amazon-bedrock"
  fi
  echo "提示: 可用 /model 切到 kimi-coding（kimi-for-coding）；海外 MiniMax 可改 defaultProvider=minimax"
  # skills/prompts：dotf agents -c 或 sync.sh pi（MCP skip）
}

install_all() {
  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/scripts/lib/runner.sh"
  local name
  for name in $(get_all_config_names --filter-os); do
    if [ "$name" = "agents" ]; then
      continue # 末尾统一 sync
    fi
    runner_run_action config "$name" || true
  done
  sync_agents all
}

# ============================================================
# 主函数
# ============================================================

main() {
  local config="${1:-}"

  if [ -z "$config" ]; then
    echo "用法: $0 <配置名|--all> [agents 选项...]"
    echo ""
    echo "可用配置:"
    for name in $(get_all_config_names); do
      printf "  %-12s %s\n" "$name" "$(get_config_desc "$name")"
    done
    echo ""
    echo "选项:"
    echo "  --all, -a       安装所有配置"
    echo "  --list          仅列出配置名"
    echo "  --list-desc     列出配置名及描述"
    echo ""
    echo "agents 附加选项（仅 agents）:"
    echo "  --profile NAME --skills-only --env-only --dry-run --strict"
    echo "诊断请用: dotf agents -d  或  dotf agents -cd"
    exit 1
  fi

  # shellcheck source=/dev/null
  source "$DOTFILES_ROOT/scripts/lib/runner.sh"

  case "$config" in
  --list)
    for name in $(get_all_config_names); do
      echo "$name"
    done
    ;;
  --list-desc)
    for name in $(get_all_config_names); do
      printf "%s\t%s\n" "$name" "$(get_config_desc "$name")"
    done
    ;;
  --all | -a) install_all ;;
  agents)
    shift
    runner_run_action config agents "$@"
    ;;
  *)
    # 约定式处理器；无处理器时 runner 走 compat
    runner_run_action config "$config"
    ;;
  esac
}

# 仅直接执行时进入 CLI；可被约定式处理器 source
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
