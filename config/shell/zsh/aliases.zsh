# Alias definitions
# You can add your custom aliases here

# Editor
if command -v nvim >/dev/null 2>&1; then
  alias vim='nvim'
fi

# Zellij
alias zlj='zellij'
alias za='zellij a'
alias zs='zellij -s'

# Herdr
alias hdr='herdr --remote'

# Kitty
if command -v kitty >/dev/null; then
  alias kssh='kitty +kitten ssh'
fi

# Ghostty (macOS cask install)
if [[ -x /Applications/Ghostty.app/Contents/MacOS/ghostty ]]; then
  alias ghostty='/Applications/Ghostty.app/Contents/MacOS/ghostty'
fi

# Example aliases
# alias ll='ls -la'
# alias gs='git status'
# alias gp='git push'

if [[ "$OSTYPE" == darwin* ]]; then
  alias ll='ls -lGh'
else
  alias ll='ls -lh --color=auto'
fi
alias py3='python3'

# git alias
alias ga='git add'
alias gaa='git add --all'
alias gc='git commit'
alias gp='git push'
alias gpu='git push -u origin $(git branch --show-current)'
alias gpt='git push --tags'
alias gpa='git push --all'
alias gl='git pull'
alias glt='git tag --sort=-creatordate | head -n 15'
alias glrt='git ls-remote --tag --sort=-creatordate | head -n 15'
alias gs='git status'
alias gcm='git commit -m'
alias gd='git diff'
alias gb='git branch'
alias gbd='git branch -D'
alias glg='git log'
alias glg1='git log -n 1 --pretty=format:"%H " | cat'
alias gck='git checkout'
alias gdh='git diff HEAD'
alias gdh1='git diff HEAD~1'
#alias gckm='git checkout main'
function gckm() {
  if [ $# -eq 0 ]; then
    # 无参数时，自动切换到主分支 (优先 main，其次 master)
    if git rev-parse --verify main >/dev/null 2>&1; then
      git checkout main
    elif git rev-parse --verify master >/dev/null 2>&1; then
      git checkout master
    else
      echo "Error: No main or master branch found" >&2
      return 1
    fi
  else
    git checkout "$@"
  fi
}
alias gckb='git checkout -b'
alias gmm='git merge main'
alias gfmm='git fetch origin main:main'
alias gsmu='git submodule update --init'
alias gtgs='git fetch --tags && git tag --sort=-creatordate --list | head -n 10'
function gptg() {
  if [[ -z "${1:-}" ]]; then
    echo "Usage: gptg <tag>" >&2
    return 1
  fi
  git tag "$1" && git push origin "$1"
}
function gpm() {
  if [[ -z "${1:-}" ]]; then
    echo "Usage: gpm <message>" >&2
    return 1
  fi
  git add . && git commit -m "$1" && git push
}

## docker
# delete container
function ddc() { docker stop "$1" && docker rm "$1"; }
alias dps='docker ps --format "table {{.ID}}\\t{{.Names}}\\t{{.Status}}\\t{{.Image}}"'
alias dpsa='docker ps --format "table {{.ID}}\\t{{.Names}}\\t{{.Status}}\\t{{.Image}}" -a'

# mvn alias
alias mvnp='mvn clean package'
alias mvnd='mvn clean deploy'
alias mvnt='mvn dependency:tree'

# arc
alias arcf='arc feature'
alias arcd='arc diff main'
alias arcp='arc diff --preview main'
alias arcl='arc land --onto main'

# codex
alias cx='codex --dangerously-bypass-approvals-and-sandbox'

# kiro-cli（已停用）
# alias kiroc='kiro-cli chat --trust-all-tools'

# qoder
alias qodercn='qoder --yolo'

# claude
alias cca='claude --permission-mode auto'
alias ccp='claude --permission-mode bypassPermissions'

# grok（permission_mode = "auto" 已由 ~/.grok/config.toml 托管，不再用 alias 注入避免干扰 --help/--version）

# others
alias rmf='rm -f'
# 重置残留的鼠标捕获(1000/1002/1003/1006)与备用屏(1049)，修复 pane 无法拖拽选中文本
alias unmouse="printf '\e[?1000l\e[?1002l\e[?1003l\e[?1006l\e[?1049l'"

# fuzzy search by filename in current directory
function findn() {
  local cd_mode=0 pattern

  [[ "$1" == "-c" ]] && { cd_mode=1; shift; }

  pattern="$1"
  if [[ -z "$pattern" ]]; then
    echo "Usage: findn [-c] <pattern>  -- fuzzy search files/dirs by name" >&2
    echo "       -c    fzf select and cd into the matched path" >&2
    return 1
  fi

  local results
  if command -v fd >/dev/null 2>&1; then
    results=$(fd -i --glob "*${pattern}*" --hidden --no-ignore-vcs)
  else
    results=$(find . -iname "*${pattern}*" 2>/dev/null)
  fi

  if [[ -z "$results" ]]; then
    echo "No matches found for: $pattern" >&2
    return 1
  fi

  if [[ $cd_mode -eq 1 ]]; then
    if ! command -v fzf >/dev/null 2>&1; then
      echo "Error: fzf is not installed" >&2
      return 1
    fi
    local selected target
    selected=$(echo "$results" | fzf --preview 'bat --color=always --style=numbers --line-range=:500 {} 2>/dev/null || cat {} 2>/dev/null || ls -la {}') || return 0
    [[ -z "$selected" ]] && return 0
    target=$([[ -d "$selected" ]] && echo "$selected" || dirname "$selected")
    cd "$target" && echo "cd: $target"
  else
    echo "$results" | sort
  fi
}
