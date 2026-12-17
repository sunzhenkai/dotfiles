#!/bin/bash
# Go 二进制工具通用安装函数

source "$SCRIPT_DIR/scripts/lib/common.sh"

# 通用 Go 项目编译安装（优先检出最新 release tag 并注入版本号，避免产出 dev 版本）
# 参数: $1=工具名称, $2=git仓库地址, $3=安装目录(可选,默认~/.local/bin), $4=ldflags Version 变量(可选)
install_go_binary() {
  local tool_name="$1"
  local git_repo="$2"
  local install_dir="${3:-$HOME/.local/bin}"
  local version_var="${4:-}"
  local tool_path="$install_dir/$tool_name"

  echo "---- Installing $tool_name binary ----"

  # 检查 go 命令是否存在
  if ! command -v go &>/dev/null; then
    echo "Error: go not found, cannot install $tool_name (run: dotf sdk -i)" >&2
    return 1
  fi

  # 检查工具是否已存在（幂等：已存在则跳过）
  if [ -f "$tool_path" ] && [ -x "$tool_path" ]; then
    echo "$tool_name is already installed at: $tool_path"
    return 0
  fi
  mkdir -p "$install_dir"

  # 解析最新语义化 tag（避免 HEAD 与 release 漂移及 dev 版本）
  local latest_tag=""
  latest_tag="$(git ls-remote --tags --refs "$git_repo" 2>/dev/null \
    | awk '{print $2}' | sed 's#^refs/tags/##' | grep -E '^v?[0-9]+\.[0-9]+' | sort -V | tail -n 1 || true)"

  local tmp_dir
  tmp_dir="$(mktemp -d)"
  echo "Building $tool_name in temporary directory: $tmp_dir"

  local repo_dir="$tmp_dir/$tool_name"
  echo "Cloning $tool_name source code${latest_tag:+ ($latest_tag)}..."
  if [ -n "$latest_tag" ]; then
    if ! git clone --depth 1 --branch "$latest_tag" "$git_repo" "$repo_dir"; then
      rm -rf "$tmp_dir"
      return 1
    fi
  else
    if ! git clone --depth 1 "$git_repo" "$repo_dir"; then
      rm -rf "$tmp_dir"
      return 1
    fi
  fi

  echo "Building $tool_name..."
  local built=0
  if [ -f "$repo_dir/Makefile" ] && command -v make >/dev/null 2>&1; then
    if [ -n "$latest_tag" ]; then
      (cd "$repo_dir" && make build "VERSION=$latest_tag") && [ -f "$repo_dir/$tool_name" ] && built=1
    else
      (cd "$repo_dir" && make build) && [ -f "$repo_dir/$tool_name" ] && built=1
    fi
  fi

  if [ "$built" -eq 0 ]; then
    local -a build_cmd=(go build)
    if [ -n "$latest_tag" ] && [ -n "$version_var" ]; then
      build_cmd+=(-ldflags "-X ${version_var}=${latest_tag}")
    fi
    build_cmd+=(-o "$repo_dir/$tool_name" .)
    if ! (cd "$repo_dir" && "${build_cmd[@]}"); then
      echo "Error: Failed to build $tool_name" >&2
      rm -rf "$tmp_dir"
      return 1
    fi
  fi

  # 原子替换落位
  local tmp_dest="${install_dir}/.${tool_name}.$$"
  cp "$repo_dir/$tool_name" "$tmp_dest"
  chmod 0755 "$tmp_dest"
  mv -f "$tmp_dest" "$tool_path"
  rm -rf "$tmp_dir"
  echo "$tool_name installed to: $tool_path"
}
