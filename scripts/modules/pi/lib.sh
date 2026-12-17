#!/bin/bash
# Pi coding agent CLI 安装
# 官方文档: https://pi.dev/docs/latest/
# 包: @earendil-works/pi-coding-agent

source "$SCRIPT_DIR/scripts/lib/common.sh"

# 从 agents/vendors/pi/settings.json 读取默认扩展包（唯一事实源）
_pi_default_packages() {
  local settings_src="$SCRIPT_DIR/agents/vendors/pi/settings.json"
  python3 - "$settings_src" <<'PY'
import json, sys
data = json.loads(open(sys.argv[1], encoding="utf-8").read())
for pkg in data.get("packages") or []:
    if isinstance(pkg, str) and pkg.strip():
        print(pkg.strip())
PY
}

_pi_installed_packages() {
  local settings_dst="$HOME/.pi/agent/settings.json"
  if [ ! -f "$settings_dst" ]; then
    return 0
  fi
  python3 - "$settings_dst" <<'PY'
import json, sys
try:
    data = json.loads(open(sys.argv[1], encoding="utf-8").read())
    for pkg in data.get("packages") or []:
        if isinstance(pkg, str) and pkg.strip():
            print(pkg.strip())
except Exception:
    pass
PY
}

# 常见 npm 全局 bin（mise / ~/.local）临时加入 PATH
_ensure_pi_path() {
  local d prefix
  prefix="$(npm prefix -g 2>/dev/null || true)"
  for d in "${prefix:+$prefix/bin}" "$HOME/.local/bin"; do
    if [[ -n "$d" && -d "$d" && ":$PATH:" != *":$d:"* ]]; then
      export PATH="$d:$PATH"
    fi
  done
}

# 安装/确保默认 pi packages（幂等，跳过已登记包，设置 PI_PACKAGES_CHANGED=0|1）
install_pi_packages() {
  _ensure_pi_path
  PI_PACKAGES_CHANGED=0

  if ! dotf_resolve_bin pi >/dev/null; then
    echo "✗ pi 未安装，无法安装 packages"
    return 1
  fi

  local installed_list pkg
  installed_list="$(_pi_installed_packages)"
  echo "正在确保 Pi packages..."
  while IFS= read -r pkg; do
    [ -n "$pkg" ] || continue
    if printf '%s\n' "$installed_list" | grep -Fxq "$pkg"; then
      continue
    fi
    echo "  → $pkg"
    if ! pi install "$pkg"; then
      echo "    镜像源失败，回退官方源重试: $pkg"
      if ! npm_config_registry=https://registry.npmjs.org pi install "$pkg"; then
        echo "✗ 安装失败: $pkg"
        return 1
      fi
    fi
    PI_PACKAGES_CHANGED=1
  done < <(_pi_default_packages)

  echo "✓ Pi packages 已就绪"
}

install_pi() {
  local pi_bin
  export PI_INSTALL_CHANGED=0
  _ensure_pi_path

  if pi_bin="$(dotf_resolve_bin pi)"; then
    echo "Pi 已安装: $pi_bin ($(pi --version 2>/dev/null || echo '?'))"
  else
    if ! command -v npm &>/dev/null; then
      echo "✗ 需要 Node.js/npm（Node ≥ 22.19）才能安装 Pi；请先: dotf sdk -i"
      return 1
    fi

    echo "正在安装 Pi coding agent（npm: @earendil-works/pi-coding-agent）..."
    if ! npm install -g @earendil-works/pi-coding-agent@latest; then
      echo "  当前镜像源安装失败，回退官方源重试..."
      if ! npm install -g @earendil-works/pi-coding-agent@latest --registry=https://registry.npmjs.org; then
        echo "✗ @earendil-works/pi-coding-agent 安装失败"
        return 1
      fi
    fi

    if command -v mise >/dev/null 2>&1; then
      mise reshim >/dev/null 2>&1 || true
    fi
    _ensure_pi_path

    if pi_bin="$(dotf_resolve_bin pi)"; then
      echo "✓ Pi 已就绪: $pi_bin"
      PI_INSTALL_CHANGED=1
    else
      echo "⚠️  安装完成但未找到 pi，请确认 npm 全局 bin 已在 PATH 中后重新打开终端"
      echo "  提示: npm prefix -g → 将其 /bin 加入 PATH"
      return 1
    fi
  fi

  install_pi_packages
  if [ "${PI_PACKAGES_CHANGED:-0}" -eq 1 ]; then
    PI_INSTALL_CHANGED=1
  fi
}
