#!/bin/bash
# SDK 管理（通过 mise）

# shellcheck source=/dev/null
source "$SCRIPT_DIR/scripts/lib/common.sh"

_sdk_current_version() {
  local tool="$1"
  mise current "$tool" 2>/dev/null | head -n 1 | tr -d '[:space:]' || true
}

_sdk_list_node_global_pkgs() {
  local old_ver="$1"
  local mise_data nm_dir npm_json

  mise_data="${MISE_DATA_DIR:-${XDG_DATA_HOME:-${HOME}/.local/share}/mise}"
  nm_dir="${mise_data}/installs/node/${old_ver}/lib/node_modules"
  npm_json="$(mise exec "node@${old_ver}" -- npm ls -g --depth=0 --json 2>/dev/null || true)"

  python3 - "$npm_json" "$nm_dir" <<'PY'
import json
import os
import sys

BUILTIN = {"corepack", "npm", "semver", "nopt", "node-gyp"}
raw_json = sys.argv[1]
nm_dir = sys.argv[2]

specs: dict[str, str] = {}

if raw_json.strip():
    try:
        data = json.loads(raw_json)
        deps = data.get("dependencies") if isinstance(data, dict) else None
        if isinstance(deps, dict):
            for name, info in deps.items():
                if name in BUILTIN:
                    continue
                ver = info.get("version") if isinstance(info, dict) else None
                specs[name] = f"{name}@{ver}" if isinstance(ver, str) and ver else name
    except Exception:
        specs = {}

if not specs and os.path.isdir(nm_dir):
    def _add_pkg(pkg_dir: str, pkg_name: str) -> None:
        if pkg_name in BUILTIN:
            return
        pkg_json = os.path.join(pkg_dir, "package.json")
        ver = ""
        if os.path.isfile(pkg_json):
            try:
                with open(pkg_json, encoding="utf-8") as fh:
                    ver = str(json.load(fh).get("version") or "").strip()
            except Exception:
                ver = ""
        specs[pkg_name] = f"{pkg_name}@{ver}" if ver else pkg_name

    for entry in sorted(os.listdir(nm_dir)):
        if entry.startswith("."):
            continue
        full = os.path.join(nm_dir, entry)
        if not os.path.isdir(full):
            continue
        if entry.startswith("@"):
            for sub in sorted(os.listdir(full)):
                sub_dir = os.path.join(full, sub)
                if os.path.isdir(sub_dir):
                    _add_pkg(sub_dir, f"{entry}/{sub}")
        else:
            _add_pkg(full, entry)

for name in sorted(specs):
    print(specs[name])
PY
}

_sdk_migrate_node_globals() {
  local old_ver="$1"
  local target_ver="$2"
  local pkg_list line
  local -a pkgs=()
  local -a failed=()

  pkg_list="$(_sdk_list_node_global_pkgs "$old_ver")"
  while IFS= read -r line; do
    if [ -n "$line" ]; then
      pkgs+=("$line")
    fi
  done <<EOF
$pkg_list
EOF

  if [ "${#pkgs[@]}" -eq 0 ]; then
    echo "  No third-party global npm packages to migrate from node@${old_ver}"
    return 0
  fi

  echo "  Migrating ${#pkgs[@]} global npm package(s) from node@${old_ver} -> node@${target_ver}: ${pkgs[*]}"
  local spec
  for spec in "${pkgs[@]}"; do
    if ! mise exec "node@${target_ver}" -- npm install -g "$spec"; then
      failed+=("$spec")
    fi
  done

  if [ "${#failed[@]}" -gt 0 ]; then
    echo "error: failed to migrate global npm package(s) to node@${target_ver}; refusing to switch node." >&2
    echo "  manual migration command: mise exec node@${target_ver} -- npm install -g ${failed[*]} && mise use -g node@${target_ver}" >&2
    return 1
  fi
  return 0
}

# 初始化 SDK（通过 mise 管理多版本）
setup_sdk() {
  echo "---- Setting up SDKs via mise ----"

  # 检查 mise 是否安装；缺失时尝试用户级官方安装（避免 minimal/remote 强绑 homebrew）
  if ! command -v mise &>/dev/null; then
    if [ -x "${HOME}/.local/bin/mise" ]; then
      export PATH="${HOME}/.local/bin:${PATH}"
    else
      local brew_bin=""
      if brew_bin="$(dotf_brew_bin 2>/dev/null)"; then
        eval "$("$brew_bin" shellenv 2>/dev/null)"
      fi
    fi
  fi
  if ! command -v mise &>/dev/null; then
    echo "mise not found, installing user-local mise to ~/.local/bin..."
    if dotf_fetch_run --interp sh "https://mise.run"; then
      export PATH="${HOME}/.local/bin:${PATH}"
    fi
  fi
  if ! command -v mise &>/dev/null; then
    echo "Error: mise not found and auto-install failed (try: brew install mise)" >&2
    return 1
  fi

  # 从单一真相源 scripts/modules/sdk/versions.sh 加载 SDK 默认版本
  local versions_file="${SCRIPT_DIR}/scripts/modules/sdk/versions.sh"
  local GO_VERSION="1.24.9"
  local PYTHON_VERSION="3.13.12"
  local NODE_VERSION="24.22.1"
  if [ -f "$versions_file" ]; then
    # shellcheck source=/dev/null
    source "$versions_file"
  fi
  local go_versions=("${DOTF_SDK_GO_VERSION:-$GO_VERSION}")
  local python_versions=("${DOTF_SDK_PYTHON_VERSION:-$PYTHON_VERSION}")
  local node_versions=("${DOTF_SDK_NODE_VERSION:-$NODE_VERSION}")
  local version current_ver

  # 安装 Go 多版本
  echo ""
  echo "Installing Go versions: ${go_versions[*]}"
  for version in "${go_versions[@]}"; do
    echo "  Installing Go $version..."
    mise install "go@${version}"
  done
  current_ver="$(_sdk_current_version go)"
  if [ "$current_ver" != "${go_versions[0]}" ]; then
    mise use -g "go@${go_versions[0]}"
    echo "  Global Go version set to: ${go_versions[0]}"
  else
    echo "  Global Go version already ${go_versions[0]}; skipping config update"
  fi

  # 安装 Python 多版本
  echo ""
  echo "Installing Python versions: ${python_versions[*]}"
  for version in "${python_versions[@]}"; do
    echo "  Installing Python $version..."
    mise install "python@${version}"
  done
  current_ver="$(_sdk_current_version python)"
  if [ "$current_ver" != "${python_versions[0]}" ]; then
    mise use -g "python@${python_versions[0]}"
    echo "  Global Python version set to: ${python_versions[0]}"
  else
    echo "  Global Python version already ${python_versions[0]}; skipping config update"
  fi

  # 安装 Node.js 多版本（切版前先迁移旧版本下的全局 npm 包）
  echo ""
  echo "Installing Node.js versions: ${node_versions[*]}"
  local current_node target_node
  current_node="$(_sdk_current_version node)"
  target_node="${node_versions[0]}"
  for version in "${node_versions[@]}"; do
    echo "  Installing Node.js $version..."
    mise install "node@${version}"
  done
  if [ -n "$current_node" ] && [ "$current_node" != "$target_node" ]; then
    if ! _sdk_migrate_node_globals "$current_node" "$target_node"; then
      return 1
    fi
  fi
  if [ "$current_node" != "$target_node" ]; then
    mise use -g "node@${target_node}"
    mise reshim >/dev/null 2>&1 || true
    echo "  Global Node.js version set to: ${target_node}"
  else
    echo "  Global Node.js version already ${target_node}; skipping config update"
  fi

  # 激活 mise 环境（将 SDK 添加到 PATH）
  eval "$(mise activate bash)"

  echo ""
  echo "SDKs installed successfully!"
  mise ls
}
