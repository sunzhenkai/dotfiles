"""跨平台包版本检查与安全升级引擎（排除 SDK / 运行时 / 编译器）。

供 `dotf outdated` 与 `dotf upgrade` 调用。所有外部命令与网络请求均通过薄辅助函数
分发，便于单元测试离线 mock。
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import registry as mod_registry

BREW_CANDIDATES = (
    "/opt/homebrew/bin/brew",
    "/usr/local/bin/brew",
    "/home/linuxbrew/.linuxbrew/bin/brew",
)

REFUSED_EXPLICIT_TARGETS = frozenset({"sdk", "golang", "cpp-dev", "system"})

EXCLUDED_BREW_BASES = frozenset(
    {
        # 版本管理器
        "mise",
        "asdf",
        "nvm",
        "fnm",
        "volta",
        "pyenv",
        "pyenv-virtualenv",
        "rbenv",
        "rustup",
        "rustup-init",
        "sdkman",
        "conda",
        "miniforge",
        "anaconda",
        "jenv",
        "goenv",
        "nodenv",
        "phpenv",
        "chruby",
        "ruby-install",
        # 语言运行时 / SDK
        "go",
        "golang",
        "python",
        "python3",
        "node",
        "nodejs",
        "openjdk",
        "java",
        "temurin",
        "zulu",
        "corretto",
        "graalvm",
        "ruby",
        "rust",
        "deno",
        "bun",
        "perl",
        "php",
        "elixir",
        "erlang",
        "zig",
        "dotnet",
        "scala",
        "kotlin",
        "gradle",
        "maven",
        "sbt",
        "composer",
        "lua",
        "luajit",
        "r",
        "julia",
        "swift",
        # 核心编译器 / 构建工具链
        "gcc",
        "llvm",
        "clang",
        "cmake",
        "ninja",
        "bear",
        "valgrind",
        "make",
        "pkg-config",
        "pkgconf",
    }
)

_EXCLUDED_BREW_PREFIXES = (
    "python3.",
    "openjdk",
    "temurin",
    "zulu",
    "corretto",
    "gcc",
    "llvm",
)

NPM_EXCLUDED_PACKAGES = frozenset(
    {"npm", "corepack", "semver", "nopt", "node-gyp", "yarn", "pnpm"}
)

NPM_PINNED_PACKAGES: dict[str, str] = {
    "docsify-cli": "5.0.0-rc.4",
}

NPM_PACKAGE_REGISTRIES: dict[str, str] = {
    "dingtalk-workspace-cli": "https://registry.npmmirror.com",
}

NPM_OFFICIAL_FALLBACK_PACKAGES = frozenset(
    {"@earendil-works/pi-coding-agent", "@agentclientprotocol/codex-acp"}
)
NPM_OFFICIAL_REGISTRY = "https://registry.npmjs.org"

_STATUS_VALUES = frozenset(
    {
        "outdated",
        "up-to-date",
        "self-update",
        "system-managed",
        "pinned",
        "excluded",
        "error",
    }
)

_VERSION_RE = re.compile(
    r"v?(\d+(?:\.\d+)+(?:-[0-9A-Za-z.]+)?(?:\+[0-9A-Za-z.]+)?)"
)
_GIT_DESCRIBE_RE = re.compile(r"^v?(\d+(?:\.\d+)+)-(\d+)-g([0-9a-f]+)$", re.IGNORECASE)


class ExcludedTargetError(ValueError):
    """显式请求了被排除的 SDK / 运行时 / 系统目标。"""


@dataclass
class BackendInfo:
    name: str
    available: bool
    path: str | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PackageItem:
    name: str
    backend: str
    current: str | None
    latest: str | None
    status: str
    upgradable: bool
    module: str | None = None
    path: str | None = None
    provenance: str | None = None
    reason: str | None = None
    upgrade_hint: str | None = None
    package_spec: str | None = None
    brew_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExcludedItem:
    name: str
    backend: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CheckReport:
    os_id: str
    backends: list[BackendInfo] = field(default_factory=list)
    items: list[PackageItem] = field(default_factory=list)
    excluded: list[ExcludedItem] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        counts = {
            "total": len(self.items),
            "outdated": 0,
            "up_to_date": 0,
            "self_update": 0,
            "system_managed": 0,
            "pinned": 0,
            "error": 0,
            "unknown": 0,
            "excluded": len(self.excluded),
            "upgradable": 0,
        }
        for item in self.items:
            if item.status == "outdated":
                counts["outdated"] += 1
            elif item.status == "up-to-date":
                counts["up_to_date"] += 1
            elif item.status == "self-update":
                counts["self_update"] += 1
            elif item.status == "system-managed":
                counts["system_managed"] += 1
            elif item.status == "pinned":
                counts["pinned"] += 1
            elif item.status == "error":
                counts["error"] += 1
            elif item.status == "unknown":
                counts["unknown"] += 1
            if item.upgradable:
                counts["upgradable"] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "os_id": self.os_id,
            "backends": [b.to_dict() for b in self.backends],
            "items": [i.to_dict() for i in self.items],
            "excluded": [e.to_dict() for e in self.excluded],
            "summary": self.summary(),
        }


@dataclass
class UpgradeResult:
    name: str
    backend: str
    before: str | None
    after: str | None
    status: str  # upgraded | unchanged | skipped | failed
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UpgradeReport:
    check: CheckReport
    results: list[UpgradeResult] = field(default_factory=list)
    dry_run: bool = False

    def summary(self) -> dict[str, int]:
        counts = {
            "total": len(self.results),
            "upgraded": 0,
            "unchanged": 0,
            "skipped": 0,
            "failed": 0,
        }
        for res in self.results:
            if res.status in counts:
                counts[res.status] += 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "check": self.check.to_dict(),
            "results": [r.to_dict() for r in self.results],
            "summary": self.summary(),
        }


# ============================================================
# 外部命令与网络薄封装（单测 mock 入口）
# ============================================================


def _run_cmd(
    argv: list[str],
    *,
    timeout: int = 15,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=merged_env,
        cwd=cwd,
        check=False,
    )


def _http_redirect_url(url: str, *, timeout: int = 10) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "dotf-package-checker/1.0"},
        method="HEAD",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return str(resp.geturl())
    except urllib.error.HTTPError as exc:
        if exc.code in (405, 403):
            req_get = urllib.request.Request(
                url,
                headers={"User-Agent": "dotf-package-checker/1.0"},
                method="GET",
            )
            with urllib.request.urlopen(req_get, timeout=timeout) as resp:
                return str(resp.geturl())
        raise


def _http_get_text(url: str, *, timeout: int = 10) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "dotf-package-checker/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _download_file(url: str, dest: Path, *, timeout: int = 120) -> None:
    if not url.startswith("https://"):
        raise ValueError(f"仅允许 https 下载: {url}")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "dotf-package-checker/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = str(resp.geturl())
        if not final_url.startswith("https://"):
            raise ValueError(f"拒绝非 https 重定向: {final_url}")
        with dest.open("wb") as fh:
            shutil.copyfileobj(resp, fh)


# ============================================================
# SDK 排除判定
# ============================================================


def is_excluded_brew_package(name: str) -> bool:
    """判断 Homebrew formula/cask 是否属于应排除的 SDK / 运行时 / 编译器。"""
    short = name.rsplit("/", 1)[-1].strip().lower()
    base = short.split("@", 1)[0]
    if base in EXCLUDED_BREW_BASES:
        return True
    return any(base.startswith(prefix) for prefix in _EXCLUDED_BREW_PREFIXES)


def _is_excluded_target_name(target: str) -> bool:
    low = target.strip().lower()
    if low in REFUSED_EXPLICIT_TARGETS:
        return True
    if low in NPM_EXCLUDED_PACKAGES:
        return True
    if is_excluded_brew_package(low):
        return True
    return False


# ============================================================
# 运行时与归属探测
# ============================================================


def _is_mise_shim(path: str) -> bool:
    mise_data = os.environ.get(
        "MISE_DATA_DIR",
        os.path.join(
            os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")),
            "mise",
        ),
    )
    return (
        path.startswith(os.path.join(mise_data, "shims") + os.sep)
        or path.startswith(os.path.expanduser("~/.local/share/mise/shims") + os.sep)
        or f"{os.sep}mise{os.sep}shims{os.sep}" in path
    )


def _resolve_executable(name: str, extra_dirs: tuple[str, ...] = ()) -> str | None:
    """按 which → PATH → extra_dirs 解析可执行文件；失效 mise shim 跳过后继续探测。"""
    candidates: list[str] = []
    seen: set[str] = set()
    found = shutil.which(name)
    if found:
        candidates.append(found)
        seen.add(found)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d:
            cand = os.path.join(d, name)
            if cand not in seen:
                candidates.append(cand)
                seen.add(cand)
    for d in extra_dirs:
        if d:
            cand = os.path.join(os.path.expanduser(d), name)
            if cand not in seen:
                candidates.append(cand)
                seen.add(cand)

    for cand in candidates:
        if not cand or not os.path.isfile(cand) or not os.access(cand, os.X_OK):
            continue
        if _is_mise_shim(cand):
            if not shutil.which("mise"):
                continue
            try:
                proc = _run_cmd(["mise", "which", name], timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                continue
            real = proc.stdout.strip()
            if proc.returncode == 0 and real and os.path.isfile(real) and os.access(real, os.X_OK):
                return real
            continue
        return cand
    return None


def resolve_brew() -> tuple[str | None, str | None]:
    """返回 (brew_bin, brew_prefix)。"""
    brew_bin = shutil.which("brew")
    if not brew_bin:
        for cand in BREW_CANDIDATES:
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                brew_bin = cand
                break
    if not brew_bin:
        return None, None
    try:
        proc = _run_cmd([brew_bin, "--prefix"], timeout=10)
        prefix = proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        prefix = ""
    if not prefix:
        prefix = str(Path(brew_bin).resolve().parent.parent)
    return brew_bin, prefix


def resolve_npm() -> tuple[str | None, str | None]:
    """返回 (npm_bin, npm_global_prefix)。失效的 mise shim 会被过滤。"""
    npm_bin = _resolve_executable("npm", ("~/.local/share/mise/shims",))
    if not npm_bin:
        return None, None
    try:
        proc = _run_cmd([npm_bin, "prefix", "-g"], timeout=10)
        prefix = proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        prefix = ""
    return npm_bin, (prefix or None)


def detect_system_pm() -> str | None:
    for pm in ("pacman", "dpkg", "rpm"):
        if shutil.which(pm):
            return pm
    return None


def resolve_tool_bin(bin_name: str, extra_dirs: tuple[str, ...] = ()) -> str | None:
    default_dirs = (
        "~/.local/bin",
        "~/.kimi-code/bin",
        "~/.gemini/antigravity/bin",
        "~/google-cloud-sdk/bin",
        "~/.local/vcpkg",
    )
    merged: list[str] = []
    for d in (*extra_dirs, *default_dirs):
        if d not in merged:
            merged.append(d)
    return _resolve_executable(bin_name, tuple(merged))


def _is_under_prefix(path: str, prefix: str | None) -> bool:
    if not prefix:
        return False
    try:
        p = Path(path).resolve()
        root = Path(prefix).resolve()
        return p == root or root in p.parents
    except OSError:
        norm_p = os.path.normpath(path)
        norm_r = os.path.normpath(prefix)
        return norm_p == norm_r or norm_p.startswith(norm_r + os.sep)


def _pkg_name_from_node_modules(path: str) -> str | None:
    parts = Path(path).parts
    for idx in range(len(parts) - 1, -1, -1):
        if parts[idx] == "node_modules" and idx + 1 < len(parts):
            first = parts[idx + 1]
            if first.startswith("@") and idx + 2 < len(parts):
                return f"{first}/{parts[idx + 2]}"
            return first
    return None


def _node_module_package_json(path: str) -> Path | None:
    cur = Path(path).parent
    for parent in (cur, *cur.parents):
        if parent.name == "node_modules":
            return None
        candidate = parent / "package.json"
        if candidate.is_file():
            return candidate
        if parent == parent.parent:
            break
    return None


def _query_system_pm_owner(pm: str, bin_path: str, real_path: str) -> str | None:
    targets = [bin_path]
    if real_path != bin_path:
        targets.append(real_path)
    for target in targets:
        try:
            if pm == "pacman":
                proc = _run_cmd(["pacman", "-Qo", target], timeout=5)
                if proc.returncode == 0:
                    # "/usr/bin/delta is owned by git-delta 0.19.2-2"
                    m = re.search(r"is owned by\s+(\S+)", proc.stdout)
                    if m:
                        return f"pacman:{m.group(1)}"
            elif pm == "dpkg":
                proc = _run_cmd(["dpkg", "-S", target], timeout=5)
                if proc.returncode == 0 and ":" in proc.stdout:
                    pkg = proc.stdout.splitlines()[0].split(":", 1)[0].strip()
                    if pkg:
                        return f"dpkg:{pkg}"
            elif pm == "rpm":
                proc = _run_cmd(["rpm", "-qf", "--qf", "%{NAME}\n", target], timeout=5)
                if proc.returncode == 0 and proc.stdout.strip():
                    pkg = proc.stdout.splitlines()[0].strip()
                    return f"rpm:{pkg}"
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def _is_user_writable(path: str) -> bool:
    p = Path(path)
    if p.exists():
        return os.access(p, os.W_OK) and os.access(p.parent, os.W_OK)
    return os.access(p.parent, os.W_OK)


def detect_binary_provenance(
    bin_path: str,
    brew_prefix: str | None,
    npm_prefix: str | None,
    system_pm: str | None,
) -> tuple[str, str | None]:
    """返回 (kind, detail):
    - ('brew', None)
    - ('npm', npm_pkg_name)
    - ('system', '<pm>:<pkg>' 或 'system:<name>')
    - ('standalone', None)
    """
    real_path = os.path.realpath(bin_path)
    if _is_under_prefix(bin_path, brew_prefix) or _is_under_prefix(real_path, brew_prefix):
        return "brew", None

    if _is_under_prefix(bin_path, npm_prefix) or _is_under_prefix(real_path, npm_prefix):
        return "npm", _pkg_name_from_node_modules(real_path)

    if system_pm:
        owner = _query_system_pm_owner(system_pm, bin_path, real_path)
        if owner:
            return "system", owner

    pkg_in_nm = _pkg_name_from_node_modules(real_path)
    if pkg_in_nm and not _is_user_writable(real_path):
        return "system", f"system:{pkg_in_nm}"

    if (bin_path.startswith("/usr/") or bin_path.startswith("/opt/")) and not _is_user_writable(bin_path):
        return "system", f"system:{Path(bin_path).name}"

    return "standalone", None


# ============================================================
# 版本提取与比较
# ============================================================


def extract_version(raw: str) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    m_git = _GIT_DESCRIBE_RE.search(text)
    if m_git:
        return f"{m_git.group(1)}-{m_git.group(2)}-g{m_git.group(3)}"
    m = _VERSION_RE.search(text)
    if m:
        return m.group(1)
    return None


def _split_version(ver: str) -> tuple[tuple[int, ...], str, bool]:
    """解析为 (主数值元组, prerelease, is_git_ahead)。"""
    cleaned = ver.strip().lstrip("vV")
    m_git = _GIT_DESCRIBE_RE.match(cleaned)
    if m_git:
        nums = tuple(int(p) for p in m_git.group(1).split("."))
        ahead = int(m_git.group(2)) > 0
        return nums, "", ahead
    core = cleaned.split("+", 1)[0]
    if "-" in core:
        main_part, pre = core.split("-", 1)
    else:
        main_part, pre = core, ""
    nums_list: list[int] = []
    for part in main_part.split("."):
        digits = re.match(r"^(\d+)", part)
        if not digits:
            break
        nums_list.append(int(digits.group(1)))
    return tuple(nums_list), pre, False


def _cmp_prerelease(left: str, right: str) -> int:
    if not left and not right:
        return 0
    if not left:
        return 1
    if not right:
        return -1
    l_parts = left.split(".")
    r_parts = right.split(".")
    for lp, rp in zip(l_parts, r_parts):
        if lp == rp:
            continue
        if lp.isdigit() and rp.isdigit():
            return -1 if int(lp) < int(rp) else 1
        if lp.isdigit():
            return -1
        if rp.isdigit():
            return 1
        return -1 if lp < rp else 1
    if len(l_parts) == len(r_parts):
        return 0
    return -1 if len(l_parts) < len(r_parts) else 1


def compare_versions(current: str, latest: str) -> int:
    """比较版本：current < latest 返回 -1，相等返回 0，current > latest 返回 1。"""
    c_nums, c_pre, c_ahead = _split_version(current)
    l_nums, l_pre, _ = _split_version(latest)
    max_len = max(len(c_nums), len(l_nums))
    c_pad = c_nums + (0,) * (max_len - len(c_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    if c_pad < l_pad:
        return -1
    if c_pad > l_pad:
        return 1
    if c_ahead and not l_pre:
        return 1
    return _cmp_prerelease(c_pre, l_pre)


# ============================================================
# 远程版本查询（零 API 限流）
# ============================================================


def _fetch_github_latest(repo: str, *, allow_tag_fallback: bool = True) -> str | None:
    url = f"https://github.com/{repo}/releases/latest"
    try:
        final_url = _http_redirect_url(url, timeout=10)
        if "/releases/tag/" in final_url:
            tag = final_url.rsplit("/releases/tag/", 1)[-1].split("?", 1)[0]
            ver = extract_version(tag)
            if ver:
                return ver
    except Exception:
        pass

    if not allow_tag_fallback:
        return None
    try:
        proc = _run_cmd(
            ["git", "ls-remote", "--tags", "--refs", f"https://github.com/{repo}.git"],
            timeout=10,
        )
        if proc.returncode != 0:
            return None
        best: str | None = None
        for line in proc.stdout.splitlines():
            if "\trefs/tags/" not in line:
                continue
            tag = line.split("\trefs/tags/", 1)[1].strip()
            ver = extract_version(tag)
            if not ver:
                continue
            if best is None or compare_versions(best, ver) < 0:
                best = ver
        return best
    except Exception:
        return None


def _fetch_npm_latest(
    pkg: str,
    registry: str | None = None,
    *,
    npm_bin: str | None = None,
) -> str | None:
    if npm_bin is None:
        npm_bin, _ = resolve_npm()
    if npm_bin:
        cmd = [npm_bin, "view", pkg, "version"]
        if registry:
            cmd.extend(["--registry", registry])
        try:
            proc = _run_cmd(cmd, timeout=10)
            if proc.returncode == 0 and proc.stdout.strip():
                return extract_version(proc.stdout) or proc.stdout.strip().splitlines()[-1].strip()
        except Exception:
            pass
        if registry is None and pkg in NPM_OFFICIAL_FALLBACK_PACKAGES:
            try:
                proc = _run_cmd(
                    [npm_bin, "view", pkg, "version", "--registry", NPM_OFFICIAL_REGISTRY],
                    timeout=10,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return extract_version(proc.stdout) or proc.stdout.strip().splitlines()[-1].strip()
            except Exception:
                pass
    # 无本地 npm 时也可查 npm registry HTTP（如独立安装的 codex）
    reg_base = (registry or NPM_OFFICIAL_REGISTRY).rstrip("/")
    try:
        body = _http_get_text(f"{reg_base}/{pkg}/latest", timeout=10)
        data = json.loads(body)
        ver = data.get("version")
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except Exception:
        pass
    return None


# ============================================================
# 工具定义表（modules.yaml 独立二进制工具）
# ============================================================


@dataclass(frozen=True)
class StandaloneToolSpec:
    module: str
    bin_name: str
    extra_dirs: tuple[str, ...] = ()
    version_args: tuple[str, ...] = ("--version",)
    brew_names: tuple[str, ...] = ()
    npm_names: tuple[str, ...] = ()
    check_kind: str = "self_update"  # url_text | github_release | github_tag | github_release_or_tag | npm_registry | gcloud | vcpkg | self_update
    check_target: str = ""
    upgrade_kind: str = "self_cmd"  # self_cmd | https_script | self_cmd_or_script | aliyun_archive | ossutil_archive | aws_installer | go_rebuild | vcpkg | manual
    upgrade_args: tuple[str, ...] = ()
    script_url: str = ""
    script_interp: str = "bash"
    script_args: tuple[str, ...] = ()
    script_env: tuple[tuple[str, str], ...] = ()
    git_repo: str = ""
    # go_rebuild：注入 `-X <go_version_var>=<vX.Y.Z>` 的包级 Version 变量
    go_version_var: str = ""


STANDALONE_TOOLS: tuple[StandaloneToolSpec, ...] = (
    StandaloneToolSpec(
        module="claude-code",
        bin_name="claude",
        version_args=("--version",),
        brew_names=("claude-code",),
        npm_names=("@anthropic-ai/claude-code",),
        check_kind="url_text",
        check_target="https://downloads.claude.ai/claude-code-releases/latest",
        upgrade_kind="self_cmd",
        upgrade_args=("update",),
    ),
    StandaloneToolSpec(
        module="antigravity",
        bin_name="agy",
        extra_dirs=("~/.gemini/antigravity/bin",),
        version_args=("--version",),
        check_kind="self_update",
        upgrade_kind="https_script",
        script_url="https://antigravity.google/cli/install.sh",
        script_interp="bash",
    ),
    StandaloneToolSpec(
        module="grok",
        bin_name="grok",
        extra_dirs=("~/.grok/bin",),
        version_args=("--version",),
        check_kind="self_update",
        upgrade_kind="self_cmd_or_script",
        upgrade_args=("update",),
        script_url="https://x.ai/cli/install.sh",
        script_interp="bash",
    ),
    StandaloneToolSpec(
        module="kimi-code",
        bin_name="kimi",
        extra_dirs=("~/.kimi-code/bin",),
        version_args=("--version",),
        check_kind="url_text",
        check_target="https://code.kimi.com/kimi-code/latest",
        upgrade_kind="self_cmd_or_script",
        upgrade_args=("upgrade", "--yes"),
        script_url="https://code.kimi.com/kimi-code/install.sh",
        script_interp="bash",
        script_env=(("KIMI_NO_MODIFY_PATH", "1"),),
    ),
    StandaloneToolSpec(
        module="opencode",
        bin_name="opencode",
        version_args=("--version",),
        brew_names=("opencode-v2", "opencode"),
        npm_names=("@opencode/cli", "opencode-ai"),
        check_kind="github_release",
        check_target="anomalyco/opencode",
        upgrade_kind="self_cmd",
        upgrade_args=("upgrade",),
    ),
    StandaloneToolSpec(
        module="codex",
        bin_name="codex",
        version_args=("--version",),
        brew_names=("codex",),
        npm_names=("@openai/codex",),
        check_kind="npm_registry",
        check_target="@openai/codex",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="pi",
        bin_name="pi",
        version_args=("--version",),
        npm_names=("@earendil-works/pi-coding-agent",),
        check_kind="npm_registry",
        check_target="@earendil-works/pi-coding-agent",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="omp",
        bin_name="omp",
        version_args=("--version",),
        check_kind="github_release",
        check_target="can1357/oh-my-pi",
        upgrade_kind="https_script",
        script_url="https://omp.sh/install",
        script_interp="sh",
        script_env=(("npm_config_registry", NPM_OFFICIAL_REGISTRY),),
    ),
    StandaloneToolSpec(
        module="omo",
        bin_name="omo",
        version_args=("--version",),
        npm_names=("omo-ai",),
        check_kind="github_release",
        check_target="code-yeongyu/oh-my-openagent",
        upgrade_kind="https_script",
        script_url="https://get.omo.dev/install.sh",
        script_interp="bash",
        script_args=("latest",),
        script_env=(("OMO_NO_MODIFY_PATH", "1"),),
    ),
    StandaloneToolSpec(
        module="zcode",
        bin_name="zcode",
        version_args=("--version",),
        npm_names=("zcode-app-cli",),
        check_kind="npm_registry",
        check_target="zcode-app-cli",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="dws",
        bin_name="dws",
        version_args=("--version",),
        npm_names=("dingtalk-workspace-cli",),
        check_kind="npm_registry",
        check_target="dingtalk-workspace-cli",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="lark-cli",
        bin_name="lark-cli",
        version_args=("--version",),
        npm_names=("@larksuite/cli",),
        check_kind="npm_registry",
        check_target="@larksuite/cli",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="herdr",
        bin_name="herdr",
        version_args=("--version",),
        check_kind="github_release",
        check_target="herdr-dev/herdr",
        upgrade_kind="self_cmd",
        upgrade_args=("update",),
    ),
    StandaloneToolSpec(
        module="d2",
        bin_name="d2",
        version_args=("--version",),
        brew_names=("d2",),
        check_kind="github_release",
        check_target="terrastruct/d2",
        upgrade_kind="https_script",
        script_url="https://d2lang.com/install.sh",
        script_interp="sh",
        script_args=("--",),
    ),
    StandaloneToolSpec(
        module="delta",
        bin_name="delta",
        version_args=("--version",),
        brew_names=("git-delta",),
        check_kind="github_release",
        check_target="dandavison/delta",
        upgrade_kind="manual",
    ),
    StandaloneToolSpec(
        module="aliyun",
        bin_name="aliyun",
        version_args=("version",),
        brew_names=("aliyun-cli",),
        check_kind="github_release",
        check_target="aliyun/aliyun-cli",
        upgrade_kind="aliyun_archive",
    ),
    StandaloneToolSpec(
        module="aws",
        bin_name="aws",
        version_args=("--version",),
        brew_names=("awscli",),
        check_kind="github_tag",
        check_target="aws/aws-cli",
        upgrade_kind="aws_installer",
    ),
    StandaloneToolSpec(
        module="gcp",
        bin_name="gcloud",
        extra_dirs=("~/google-cloud-sdk/bin",),
        version_args=("version",),
        check_kind="gcloud",
        upgrade_kind="self_cmd",
        upgrade_args=("components", "update", "--quiet"),
    ),
    StandaloneToolSpec(
        module="ossutil",
        bin_name="ossutil",
        version_args=("version",),
        check_kind="github_release",
        check_target="aliyun/ossutil",
        upgrade_kind="ossutil_archive",
    ),
    StandaloneToolSpec(
        module="vcpkg",
        bin_name="vcpkg",
        extra_dirs=("~/.local/vcpkg",),
        version_args=("version",),
        check_kind="vcpkg",
        upgrade_kind="vcpkg",
    ),
    StandaloneToolSpec(
        module="senv",
        bin_name="senv",
        version_args=("version",),
        brew_names=("senv", "solo-kingdom/tap/senv"),
        check_kind="github_release_or_tag",
        check_target="solo-kingdom/senv",
        upgrade_kind="go_rebuild",
        git_repo="https://github.com/solo-kingdom/senv.git",
        go_version_var="github.com/wii/senv/cmd.Version",
    ),
    StandaloneToolSpec(
        module="grepom",
        bin_name="grepom",
        version_args=("version",),
        brew_names=("grepom",),
        check_kind="github_release_or_tag",
        check_target="sunzhenkai/grepom",
        upgrade_kind="go_rebuild",
        git_repo="https://github.com/sunzhenkai/grepom.git",
        go_version_var="github.com/wii/grepom/cmd.Version",
    ),
    StandaloneToolSpec(
        module="mdserve",
        bin_name="mdserve",
        version_args=("version",),
        brew_names=("mdserve",),
        check_kind="github_release_or_tag",
        check_target="sunzhenkai/mdserve",
        upgrade_kind="self_cmd",
        upgrade_args=("update",),
    ),
)

STANDALONE_BY_MODULE: dict[str, StandaloneToolSpec] = {
    spec.module: spec for spec in STANDALONE_TOOLS
}

_SYSTEM_UPGRADE_HINTS = {
    "pacman": "sudo pacman -S {pkg}",
    "dpkg": "sudo apt update && sudo apt install --only-upgrade {pkg}",
    "rpm": "sudo dnf upgrade {pkg}",
}


def _build_system_hint(provenance: str | None) -> str | None:
    if not provenance or ":" not in provenance:
        return None
    pm, pkg = provenance.split(":", 1)
    tmpl = _SYSTEM_UPGRADE_HINTS.get(pm)
    if not tmpl:
        return None
    return tmpl.format(pkg=pkg)


def _read_local_version(bin_path: str, version_args: tuple[str, ...]) -> str | None:
    real_path = os.path.realpath(bin_path)
    pkg_json = _node_module_package_json(real_path)
    if pkg_json is not None:
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            ver = data.get("version")
            if isinstance(ver, str) and ver.strip():
                return extract_version(ver) or ver.strip()
        except Exception:
            pass

    try:
        proc = _run_cmd([bin_path, *version_args], timeout=5)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        ver = extract_version(combined)
        if proc.returncode == 0 and ver:
            return ver
    except (OSError, subprocess.TimeoutExpired):
        return None

    # 部分工具在只读 HOME 沙箱下会因创建 ~/.<tool> 目录失败而退出，临时 HOME 再试一次只读查询
    try:
        with tempfile.TemporaryDirectory(prefix="dotf-ver-") as tmp_home:
            proc = _run_cmd([bin_path, *version_args], timeout=5, env={"HOME": tmp_home})
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            ver = extract_version(combined)
            if proc.returncode == 0 and ver:
                return ver
    except Exception:
        pass
    return None


# ============================================================
# 各后端探测逻辑
# ============================================================


def _check_brew_backend(
    brew_bin: str,
    *,
    offline: bool,
) -> tuple[list[PackageItem], list[ExcludedItem], set[str]]:
    items: list[PackageItem] = []
    excluded: list[ExcludedItem] = []
    seen_names: set[str] = set()

    if not offline:
        try:
            _run_cmd([brew_bin, "update", "--quiet"], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass

    outdated_formulae: dict[str, tuple[str | None, str | None]] = {}
    outdated_casks: dict[str, tuple[str | None, str | None]] = {}
    try:
        proc = _run_cmd(
            [brew_bin, "outdated", "--json=v2"],
            timeout=20,
            env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            for entry in data.get("formulae") or []:
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                installed = entry.get("installed_versions") or []
                cur = str(installed[-1]) if installed else None
                latest = str(entry.get("current_version") or "") or None
                outdated_formulae[name] = (cur, latest)
            for entry in data.get("casks") or []:
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                installed = entry.get("installed_versions") or []
                if isinstance(installed, list):
                    cur = str(installed[-1]) if installed else None
                else:
                    cur = str(installed) if installed else None
                latest = str(entry.get("current_version") or "") or None
                outdated_casks[name] = (cur, latest)
    except Exception:
        pass

    def _collect_installed(args: list[str], kind: str, outdated_map: dict[str, tuple[str | None, str | None]]) -> None:
        installed_map: dict[str, str | None] = {}
        try:
            proc = _run_cmd(
                [brew_bin, *args],
                timeout=15,
                env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = line.strip().split()
                    if not parts:
                        continue
                    pkg_name = parts[0]
                    ver = parts[-1] if len(parts) > 1 else None
                    installed_map[pkg_name] = ver
        except Exception:
            pass

        for pkg_name, (cur, latest) in outdated_map.items():
            installed_map.setdefault(pkg_name, cur)

        for pkg_name in sorted(installed_map):
            short = pkg_name.rsplit("/", 1)[-1]
            seen_names.add(pkg_name)
            seen_names.add(short)
            if is_excluded_brew_package(pkg_name):
                excluded.append(
                    ExcludedItem(
                        name=pkg_name,
                        backend="brew",
                        reason="sdk/runtime/compiler excluded",
                    )
                )
                continue
            cur = installed_map[pkg_name]
            if pkg_name in outdated_map:
                o_cur, o_latest = outdated_map[pkg_name]
                cur = o_cur or cur
                items.append(
                    PackageItem(
                        name=pkg_name,
                        backend="brew",
                        current=cur,
                        latest=o_latest,
                        status="outdated",
                        upgradable=True,
                        brew_kind=kind,
                    )
                )
            else:
                items.append(
                    PackageItem(
                        name=pkg_name,
                        backend="brew",
                        current=cur,
                        latest=cur,
                        status="up-to-date",
                        upgradable=False,
                        brew_kind=kind,
                    )
                )

    _collect_installed(["list", "--formula", "--versions"], "formula", outdated_formulae)
    _collect_installed(["list", "--cask", "--versions"], "cask", outdated_casks)
    return items, excluded, seen_names


def _check_npm_backend(
    npm_bin: str,
    *,
    offline: bool,
) -> tuple[list[PackageItem], list[ExcludedItem], set[str]]:
    items: list[PackageItem] = []
    excluded: list[ExcludedItem] = []
    seen_names: set[str] = set()

    installed: dict[str, str | None] = {}
    try:
        proc = _run_cmd([npm_bin, "ls", "-g", "--depth=0", "--json"], timeout=15)
        if proc.stdout.strip():
            data = json.loads(proc.stdout)
            deps = data.get("dependencies")
            if isinstance(deps, dict):
                for pkg_name, info in deps.items():
                    if not isinstance(pkg_name, str) or not pkg_name:
                        continue
                    ver = info.get("version") if isinstance(info, dict) else None
                    installed[pkg_name] = str(ver) if isinstance(ver, str) and ver else None
    except Exception:
        return items, excluded, seen_names

    to_query: list[tuple[str, str | None]] = []
    for pkg_name in sorted(installed):
        seen_names.add(pkg_name)
        cur = installed[pkg_name]
        if pkg_name in NPM_EXCLUDED_PACKAGES:
            excluded.append(
                ExcludedItem(name=pkg_name, backend="npm", reason="npm builtin/core excluded")
            )
            continue
        if pkg_name in NPM_PINNED_PACKAGES:
            pinned_ver = NPM_PINNED_PACKAGES[pkg_name]
            items.append(
                PackageItem(
                    name=pkg_name,
                    backend="npm",
                    current=cur,
                    latest=pinned_ver,
                    status="pinned",
                    upgradable=False,
                    reason=f"pinned at {pinned_ver}",
                )
            )
            continue
        to_query.append((pkg_name, cur))

    if offline:
        for pkg_name, cur in to_query:
            items.append(
                PackageItem(
                    name=pkg_name,
                    backend="npm",
                    current=cur,
                    latest=None,
                    status="up-to-date" if cur else "error",
                    upgradable=False,
                    reason="offline check",
                )
            )
        return items, excluded, seen_names

    def _probe(entry: tuple[str, str | None]) -> PackageItem:
        pkg_name, cur = entry
        reg = NPM_PACKAGE_REGISTRIES.get(pkg_name)
        latest = _fetch_npm_latest(pkg_name, registry=reg, npm_bin=npm_bin)
        if latest is None:
            return PackageItem(
                name=pkg_name,
                backend="npm",
                current=cur,
                latest=None,
                status="error",
                upgradable=False,
                reason="failed to query npm registry",
            )
        if cur and compare_versions(cur, latest) < 0:
            return PackageItem(
                name=pkg_name,
                backend="npm",
                current=cur,
                latest=latest,
                status="outdated",
                upgradable=True,
            )
        return PackageItem(
            name=pkg_name,
            backend="npm",
            current=cur,
            latest=latest,
            status="up-to-date",
            upgradable=False,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        items.extend(pool.map(_probe, to_query))

    return items, excluded, seen_names


def _query_system_updates(system_pm: str | None) -> dict[str, str]:
    updates: dict[str, str] = {}
    if not system_pm:
        return updates
    try:
        if system_pm == "pacman":
            proc = _run_cmd(["pacman", "-Qu"], timeout=10)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    # "git-delta 0.19.2-2 -> 0.19.3-1"
                    parts = line.strip().split()
                    if len(parts) >= 4 and parts[2] == "->":
                        updates[parts[0]] = parts[3]
        elif system_pm == "dpkg":
            proc = _run_cmd(["apt", "list", "--upgradable"], timeout=10)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if "/" not in line or line.startswith("Listing"):
                        continue
                    pkg = line.split("/", 1)[0].strip()
                    parts = line.split()
                    if len(parts) >= 2:
                        updates[pkg] = parts[1]
        elif system_pm == "rpm" and shutil.which("dnf"):
            proc = _run_cmd(["dnf", "check-update", "--quiet"], timeout=15)
            # dnf check-update returns 100 when updates are available
            if proc.returncode in (0, 100):
                for line in proc.stdout.splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and "." in parts[0]:
                        pkg = parts[0].rsplit(".", 1)[0]
                        updates[pkg] = parts[1]
    except Exception:
        pass
    return updates


_COMPARABLE_CHECK_KINDS = frozenset(
    {"url_text", "github_release", "github_tag", "github_release_or_tag", "npm_registry"}
)

_UNKNOWN_CURRENT_REASON = "current version unreadable; cannot verify (manual confirmation required)"


def _compare_probe_result(
    latest: str,
    current: str | None,
    *,
    manual: bool = False,
) -> tuple[str, bool, str | None]:
    """按 current/latest 得出 (status, upgradable, reason)。

    current 缺失或不可解析时返回 unknown：没有可信基线就不能断言 up-to-date。
    """
    if not current:
        return "unknown", False, _UNKNOWN_CURRENT_REASON
    if compare_versions(current, latest) < 0:
        if manual:
            return "outdated", False, "manual upgrade required"
        return "outdated", True, None
    return "up-to-date", False, None


def _probe_standalone_remote(spec: StandaloneToolSpec, current: str | None) -> tuple[str | None, str, bool, str | None]:
    """返回 (latest, status, upgradable, reason)。"""
    kind = spec.check_kind
    target = spec.check_target
    is_manual = spec.upgrade_kind == "manual"

    if kind == "self_update":
        return None, "self-update", not is_manual, "upstream uses installer/self-update"

    if kind == "url_text":
        try:
            text = _http_get_text(target, timeout=10).strip()
            latest = extract_version(text) or text
            if not latest:
                return None, "error", False, "empty version response"
            status, upgradable, reason = _compare_probe_result(latest, current, manual=is_manual)
            return latest, status, upgradable, reason
        except Exception as exc:
            return None, "error", False, str(exc)

    if kind in ("github_release", "github_tag", "github_release_or_tag"):
        allow_fallback = kind != "github_release"
        latest = _fetch_github_latest(target, allow_tag_fallback=allow_fallback)
        if latest is None:
            if spec.upgrade_kind == "self_cmd":
                return None, "self-update", True, "release metadata unavailable; self-update available"
            return None, "error", False, f"failed to query github:{target}"
        status, upgradable, reason = _compare_probe_result(latest, current, manual=is_manual)
        return latest, status, upgradable, reason

    if kind == "npm_registry":
        latest = _fetch_npm_latest(target, registry=NPM_PACKAGE_REGISTRIES.get(target))
        if latest is None:
            return None, "error", False, f"failed to query npm:{target}"
        status, upgradable, reason = _compare_probe_result(latest, current, manual=is_manual)
        return latest, status, upgradable, reason

    if kind == "gcloud":
        return None, "self-update", True, "managed by gcloud components update"

    if kind == "vcpkg":
        return None, "self-update", True, "git checkout; update via git pull + bootstrap"

    return None, "self-update", True, None


def _check_standalone_backend(
    *,
    brew_prefix: str | None,
    npm_prefix: str | None,
    system_pm: str | None,
    brew_names_seen: set[str],
    npm_names_seen: set[str],
    brew_items: list[PackageItem],
    npm_items: list[PackageItem],
    offline: bool,
    only_modules: set[str] | None = None,
) -> tuple[list[PackageItem], bool, set[tuple[str, str]]]:
    """返回 (standalone_items, has_system_managed, shadowed_backend_items)。

    PATH 实际命中的二进制优先于同名 brew/npm 包：只有命中对象确属 brew/npm 时才去重；
    双装且 PATH 命中 standalone 时隐藏同名 brew/npm 条目（按 (backend, name) 返回）。
    """
    items: list[PackageItem] = []
    has_system_managed = False
    pending_probes: list[tuple[StandaloneToolSpec, PackageItem, str | None]] = []
    shadowed: set[tuple[str, str]] = set()

    def _mark_backend_module(
        targets: list[PackageItem], names: tuple[str, ...], module: str, *, match_short: bool
    ) -> None:
        for item in targets:
            candidate = item.name.rsplit("/", 1)[-1] if match_short else item.name
            if candidate in names and item.module is None:
                item.module = module

    for spec in STANDALONE_TOOLS:
        if only_modules is not None and spec.module not in only_modules:
            continue
        brew_hit = any(bn in brew_names_seen for bn in spec.brew_names)
        npm_hit = any(nn in npm_names_seen for nn in spec.npm_names)

        if spec.module == "vcpkg":
            vcpkg_root = os.environ.get("VCPKG_ROOT", "").strip()
            vcpkg_dirs = (vcpkg_root, "~/.local/vcpkg") if vcpkg_root else ("~/.local/vcpkg",)
            bin_path = resolve_tool_bin("vcpkg", vcpkg_dirs)
            if not bin_path:
                continue
        else:
            bin_path = resolve_tool_bin(spec.bin_name, spec.extra_dirs)
            if not bin_path:
                _mark_backend_module(brew_items, spec.brew_names, spec.module, match_short=True)
                _mark_backend_module(npm_items, spec.npm_names, spec.module, match_short=False)
                continue

        prov_kind, prov_detail = detect_binary_provenance(
            bin_path, brew_prefix, npm_prefix, system_pm
        )
        if prov_kind == "brew":
            # 归属 brew 的二进制始终不接管（即使 brew 清单未列出同名包）
            _mark_backend_module(brew_items, spec.brew_names, spec.module, match_short=True)
            continue
        if npm_hit and prov_kind == "npm" and (prov_detail is None or prov_detail in npm_names_seen):
            _mark_backend_module(npm_items, spec.npm_names, spec.module, match_short=False)
            continue

        shadow_note: str | None = None
        if brew_hit or npm_hit:
            # 同名包另有 brew/npm 副本，但 PATH 命中的是别的对象：以实际执行对象为准
            for brew_item in brew_items:
                if brew_item.name.rsplit("/", 1)[-1] in spec.brew_names:
                    shadowed.add((brew_item.backend, brew_item.name))
            for npm_item in npm_items:
                if npm_item.name in spec.npm_names:
                    shadowed.add((npm_item.backend, npm_item.name))
            shadow_note = "same-name brew/npm copy shadowed by PATH binary"

        current = _read_local_version(bin_path, spec.version_args)

        if prov_kind == "system":
            has_system_managed = True
            reason = "managed by system package manager"
            if shadow_note:
                reason = f"{reason}; {shadow_note}"
            items.append(
                PackageItem(
                    name=spec.module,
                    backend="standalone",
                    module=spec.module,
                    current=current,
                    latest=None,
                    status="system-managed",
                    upgradable=False,
                    path=bin_path,
                    provenance=prov_detail,
                    reason=reason,
                    upgrade_hint=_build_system_hint(prov_detail),
                )
            )
            continue

        if spec.module == "aws" and platform.system() == "Darwin" and bin_path.startswith("/usr/local/"):
            has_system_managed = True
            items.append(
                PackageItem(
                    name="aws",
                    backend="standalone",
                    module="aws",
                    current=current,
                    latest=None,
                    status="system-managed",
                    upgradable=False,
                    path=bin_path,
                    provenance="system:awscli-pkg",
                    reason="macOS pkg install requires sudo",
                )
            )
            continue

        item = PackageItem(
            name=spec.module,
            backend="standalone",
            module=spec.module,
            current=current,
            latest=None,
            status="up-to-date" if offline else "self-update",
            upgradable=False if offline else True,
            path=bin_path,
            provenance="standalone",
            reason="offline check" if offline else None,
        )
        if offline:
            if spec.check_kind == "self_update":
                item.status = "self-update"
            elif spec.check_kind in _COMPARABLE_CHECK_KINDS and not current:
                item.status = "unknown"
                item.reason = "offline check; current version unreadable"
            if shadow_note:
                item.reason = "; ".join(p for p in (item.reason, shadow_note) if p)
            items.append(item)
        else:
            pending_probes.append((spec, item, shadow_note))

    if pending_probes:
        def _run_probe(pair: tuple[StandaloneToolSpec, PackageItem, str | None]) -> PackageItem:
            spec, item, shadow_note = pair
            latest, status, upgradable, reason = _probe_standalone_remote(spec, item.current)
            item.latest = latest
            item.status = status
            item.upgradable = upgradable
            item.reason = "; ".join(p for p in (reason, shadow_note) if p) or None
            return item

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            items.extend(pool.map(_run_probe, pending_probes))

    # codex 配套 ACP 适配器随 codex 模块一并检查/升级，不受 codex 本身来自 brew/standalone 的归属影响
    if only_modules is None or "codex" in only_modules:
        _mark_backend_module(
            npm_items, ("@agentclientprotocol/codex-acp",), "codex", match_short=False
        )

    # claude-plugins 与 pi-packages 扩展检查（仅当工具在位且已配置扩展时）
    if only_modules is None or "claude-plugins" in only_modules:
        claude_bin = resolve_tool_bin("claude")
        if claude_bin:
            try:
                proc = _run_cmd([claude_bin, "plugin", "list"], timeout=5)
                if proc.returncode == 0 and proc.stdout.strip():
                    items.append(
                        PackageItem(
                            name="claude-plugins",
                            backend="standalone",
                            module="claude-plugins",
                            current="installed",
                            latest=None,
                            status="self-update",
                            upgradable=not offline,
                            path=claude_bin,
                            provenance="standalone",
                            reason="offline check" if offline else "claude plugin marketplace + plugins",
                        )
                    )
            except Exception:
                pass

    if only_modules is None or "pi" in only_modules or "pi-packages" in only_modules:
        pi_bin = resolve_tool_bin("pi")
        if pi_bin:
            pi_settings = Path(os.path.expanduser("~/.pi/agent/settings.json"))
            if pi_settings.is_file():
                try:
                    cfg = json.loads(pi_settings.read_text(encoding="utf-8"))
                    pkgs = cfg.get("packages") if isinstance(cfg, dict) else None
                    if isinstance(pkgs, list) and pkgs:
                        items.append(
                            PackageItem(
                                name="pi-packages",
                                backend="standalone",
                                module="pi",
                                current=f"{len(pkgs)} pkg(s)",
                                latest=None,
                                status="self-update",
                                upgradable=not offline,
                                path=pi_bin,
                                provenance="standalone",
                                reason="offline check" if offline else "pi update",
                            )
                        )
                except Exception:
                    pass

    if not offline and has_system_managed and system_pm:
        sys_updates = _query_system_updates(system_pm)
        if sys_updates:
            for item in items:
                if item.status == "system-managed" and item.provenance and ":" in item.provenance:
                    _, pkg = item.provenance.split(":", 1)
                    if pkg in sys_updates:
                        item.latest = sys_updates[pkg]

    return items, has_system_managed, shadowed


# ============================================================
# 目标校验与过滤
# ============================================================


def _resolve_target_aliases(targets: list[str]) -> list[str]:
    try:
        mods = mod_registry.load_registry()
    except SystemExit:
        mods = []
    resolved: list[str] = []
    for raw in targets:
        t = raw.strip()
        if not t:
            continue
        if _is_excluded_target_name(t):
            raise ExcludedTargetError(
                f"'{t}' 属于受保护的 SDK / 运行时 / 编译器或系统包，已排除自动检查与升级"
            )
        mod = mod_registry.find_module(mods, t) if mods else None
        canonical = str(mod["name"]) if mod and mod.get("name") else t
        if _is_excluded_target_name(canonical):
            raise ExcludedTargetError(
                f"'{t}' 属于受保护的 SDK / 运行时 / 编译器或系统包，已排除自动检查与升级"
            )
        resolved.append(canonical)
    return resolved


def validate_and_filter_targets(
    report: CheckReport,
    targets: list[str] | None,
) -> tuple[list[PackageItem], list[str]]:
    """按后端名、模块名或包名过滤 report.items；返回 (匹配项, 未在本机匹配到的目标)。"""
    if not targets:
        return list(report.items), []

    resolved = _resolve_target_aliases(targets)
    matched: list[PackageItem] = []
    seen_keys: set[tuple[str, str]] = set()
    unmatched: list[str] = []

    for target in resolved:
        t_low = target.lower()
        found_for_target = False
        for item in report.items:
            short = item.name.rsplit("/", 1)[-1].lower()
            if (
                t_low == item.backend.lower()
                or (t_low == "tools" and item.backend == "standalone")
                or t_low == item.name.lower()
                or t_low == short
                or (item.module and t_low == item.module.lower())
            ):
                found_for_target = True
                key = (item.backend, item.name)
                if key not in seen_keys:
                    seen_keys.add(key)
                    matched.append(item)
        if not found_for_target:
            unmatched.append(target)

    return matched, unmatched


# ============================================================
# 对外入口：检查与升级
# ============================================================


def _plan_backend_scope(
    resolved_targets: list[str] | None,
) -> tuple[bool, bool, set[str] | None]:
    """返回 (need_brew, need_npm, standalone_modules_or_None)。"""
    if not resolved_targets:
        return True, True, None
    need_brew = False
    need_npm = False
    standalone_all = False
    standalone_mods: set[str] = set()
    for target in resolved_targets:
        low = target.lower()
        if low == "brew":
            need_brew = True
        elif low == "npm":
            need_npm = True
        elif low in ("standalone", "tools"):
            standalone_all = True
            need_brew = True
            need_npm = True
        elif low in ("claude-plugins", "pi-packages"):
            standalone_mods.add(low)
        elif low in STANDALONE_BY_MODULE:
            spec = STANDALONE_BY_MODULE[low]
            standalone_mods.add(spec.module)
            if spec.brew_names:
                need_brew = True
            if spec.npm_names:
                need_npm = True
        else:
            # 可能是具体 brew/npm 包名
            need_brew = True
            need_npm = True
            standalone_all = True
    return need_brew, need_npm, (None if standalone_all else standalone_mods)


def check_packages(
    *,
    targets: list[str] | None = None,
    offline: bool = False,
) -> CheckReport:
    resolved_targets = _resolve_target_aliases(targets) if targets else None
    need_brew, need_npm, standalone_scope = _plan_backend_scope(resolved_targets)

    os_id = mod_registry.detect_os()
    brew_bin, brew_prefix = resolve_brew()
    npm_bin, npm_prefix = resolve_npm()
    system_pm = detect_system_pm()

    backends: list[BackendInfo] = [
        BackendInfo(name="brew", available=bool(brew_bin), path=brew_bin, detail=brew_prefix),
        BackendInfo(name="npm", available=bool(npm_bin), path=npm_bin, detail=npm_prefix),
        BackendInfo(name="standalone", available=True, detail=system_pm or "user-local"),
    ]

    all_items: list[PackageItem] = []
    all_excluded: list[ExcludedItem] = []
    brew_names_seen: set[str] = set()
    npm_names_seen: set[str] = set()
    brew_items: list[PackageItem] = []
    npm_items: list[PackageItem] = []

    if brew_bin and need_brew:
        brew_items, brew_excluded, brew_names_seen = _check_brew_backend(
            brew_bin, offline=offline
        )
        all_items.extend(brew_items)
        all_excluded.extend(brew_excluded)

    if npm_bin and need_npm:
        npm_items, npm_excluded, npm_names_seen = _check_npm_backend(
            npm_bin, offline=offline
        )
        all_items.extend(npm_items)
        all_excluded.extend(npm_excluded)

    if standalone_scope is None or standalone_scope:
        standalone_items, _, shadowed_backend_items = _check_standalone_backend(
            brew_prefix=brew_prefix,
            npm_prefix=npm_prefix,
            system_pm=system_pm,
            brew_names_seen=brew_names_seen,
            npm_names_seen=npm_names_seen,
            brew_items=brew_items,
            npm_items=npm_items,
            offline=offline,
            only_modules=standalone_scope,
        )
        if shadowed_backend_items:
            all_items = [
                item for item in all_items if (item.backend, item.name) not in shadowed_backend_items
            ]
        all_items.extend(standalone_items)

    return CheckReport(
        os_id=os_id,
        backends=backends,
        items=all_items,
        excluded=all_excluded,
    )


def _run_https_script(
    url: str,
    interp: str,
    args: tuple[str, ...] = (),
    env_pairs: tuple[tuple[str, str], ...] = (),
) -> tuple[bool, str]:
    if not url.startswith("https://"):
        return False, f"仅允许 https 脚本: {url}"
    with tempfile.TemporaryDirectory(prefix="dotf-script-") as tmp_dir:
        script_path = Path(tmp_dir) / "install.sh"
        try:
            _download_file(url, script_path, timeout=120)
        except Exception as exc:
            return False, f"下载失败: {exc}"
        try:
            raw = script_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return False, f"读取脚本失败: {exc}"
        first_line = raw.splitlines()[0] if raw.splitlines() else ""
        if not raw.strip() or not first_line.startswith("#!"):
            return False, f"下载内容不是有效 shell 脚本（首行无 #!）: {url}"
        env_map = dict(env_pairs)
        try:
            proc = _run_cmd([interp, str(script_path), *args], timeout=300, env=env_map)
        except Exception as exc:
            return False, f"执行失败: {exc}"
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            tail = err[-1] if err else f"exit {proc.returncode}"
            return False, f"安装脚本退出 {proc.returncode}: {tail}"
        return True, "upgraded via official script"


def _atomic_install_binary(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        tmp_path.chmod(0o755)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _safe_extract_zip(archive: Path, dest: Path) -> None:
    """安全解压 zip：防路径穿越，并保留 POSIX 权限位与软链（如 awscli-exe）。"""
    dest_root = dest.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        for info in zf.infolist():
            member = Path(info.filename)
            if member.is_absolute() or ".." in member.parts:
                raise ValueError(f"拒绝不安全 zip 路径: {info.filename}")
            target = (dest_root / member).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(f"zip 路径越界: {info.filename}") from exc
            unix_mode = info.external_attr >> 16
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(unix_mode):
                link_target = zf.read(info).decode("utf-8")
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(link_target, target)
            else:
                with zf.open(info, "r") as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
                perm = unix_mode & 0o777
                if perm:
                    os.chmod(target, perm)


def _upgrade_aliyun_archive(item: PackageItem) -> tuple[bool, str]:
    arch_map = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
    os_map = {"Linux": "linux", "Darwin": "macosx"}
    arch = arch_map.get(platform.machine())
    os_name = os_map.get(platform.system())
    if not arch or not os_name:
        return False, f"不支持的平台: {platform.system()} {platform.machine()}"

    version = item.latest or _fetch_github_latest("aliyun/aliyun-cli")
    if not version:
        return False, "无法获取 aliyun-cli 最新版本号"

    filename = f"aliyun-cli-{os_name}-{version}-{arch}.tgz"
    url = f"https://github.com/aliyun/aliyun-cli/releases/download/v{version}/{filename}"
    dest = Path(item.path or os.path.expanduser("~/.local/bin/aliyun"))
    with tempfile.TemporaryDirectory(prefix="dotf-aliyun-") as tmp_dir:
        tmp = Path(tmp_dir)
        archive = tmp / filename
        try:
            _download_file(url, archive)
            with tarfile.open(archive, "r:gz") as tf:
                tf.extractall(tmp, filter="data")
            extracted = tmp / "aliyun"
            if not extracted.is_file():
                return False, "压缩包中未找到 aliyun 二进制"
            _atomic_install_binary(extracted, dest)
        except Exception as exc:
            return False, f"aliyun 升级失败: {exc}"
    return True, f"updated to {version}"


def _upgrade_ossutil_archive(item: PackageItem) -> tuple[bool, str]:
    arch_map = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
    os_map = {"Linux": "linux", "Darwin": "mac"}
    arch = arch_map.get(platform.machine())
    os_name = os_map.get(platform.system())
    if not arch or not os_name:
        return False, f"不支持的平台: {platform.system()} {platform.machine()}"

    version = item.latest or _fetch_github_latest("aliyun/ossutil")
    if not version:
        return False, "无法获取 ossutil 最新版本号"

    filename = f"ossutil-{version}-{os_name}-{arch}.zip"
    url = f"https://gosspublic.alicdn.com/ossutil/v2/{version}/{filename}"
    dest = Path(item.path or os.path.expanduser("~/.local/bin/ossutil"))
    with tempfile.TemporaryDirectory(prefix="dotf-ossutil-") as tmp_dir:
        tmp = Path(tmp_dir)
        archive = tmp / filename
        try:
            _download_file(url, archive)
            _safe_extract_zip(archive, tmp)
            extracted = tmp / f"ossutil-{version}-{os_name}-{arch}" / "ossutil"
            if not extracted.is_file():
                return False, "压缩包中未找到 ossutil 二进制"
            _atomic_install_binary(extracted, dest)
        except Exception as exc:
            return False, f"ossutil 升级失败: {exc}"
    return True, f"updated to {version}"


def _upgrade_aws_linux(item: PackageItem) -> tuple[bool, str]:
    if platform.system() != "Linux":
        return False, "macOS awscli 为系统安装包，请手动升级"
    arch_map = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
    arch = arch_map.get(platform.machine())
    if not arch:
        return False, f"不支持的架构: {platform.machine()}"
    url = f"https://awscli.amazonaws.com/awscli-exe-linux-{arch}.zip"
    install_dir = os.path.expanduser("~/.local/aws-cli")
    bin_dir = os.path.expanduser("~/.local/bin")
    with tempfile.TemporaryDirectory(prefix="dotf-aws-") as tmp_dir:
        tmp = Path(tmp_dir)
        archive = tmp / "awscliv2.zip"
        try:
            _download_file(url, archive)
            _safe_extract_zip(archive, tmp)
            installer = tmp / "aws" / "install"
            installer.chmod(0o755)
            proc = _run_cmd(
                [str(installer), "--install-dir", install_dir, "--bin-dir", bin_dir, "--update"],
                timeout=180,
            )
            if proc.returncode != 0:
                return False, f"aws install --update 失败（exit {proc.returncode}）"
        except Exception as exc:
            return False, f"aws 升级失败: {exc}"
    return True, "aws cli updated"


def _go_rebuild_version(item: PackageItem, spec: StandaloneToolSpec) -> str | None:
    """目标版本（不带 v 前缀），用于注入 -X ...Version。"""
    if item.latest:
        return item.latest
    return _fetch_github_latest(
        spec.check_target,
        allow_tag_fallback=spec.check_kind != "github_release",
    )


def _build_go_rebuild_binary(
    repo_dir: Path, out_bin: Path, spec: StandaloneToolSpec, version: str
) -> str:
    """优先 make build（复用仓库 Makefile 的 ldflags），失败则回退 go build -ldflags。

    返回空串表示成功，否则返回错误信息。
    """
    make_bin = shutil.which("make")
    if make_bin and (repo_dir / "Makefile").is_file():
        proc = _run_cmd(
            [make_bin, "build", f"VERSION={version}"],
            timeout=180,
            cwd=str(repo_dir),
        )
        if proc.returncode == 0 and out_bin.is_file():
            return ""

    ldflags: list[str] = []
    if spec.go_version_var:
        ldflags = ["-ldflags", f"-X {spec.go_version_var}={version}"]
    proc = _run_cmd(["go", "build", *ldflags, "-o", str(out_bin), "."], timeout=180, cwd=str(repo_dir))
    if proc.returncode != 0 or not out_bin.is_file():
        return f"go build 失败: {spec.bin_name}"
    return ""


def _upgrade_go_rebuild(item: PackageItem, spec: StandaloneToolSpec) -> tuple[bool, str]:
    if not shutil.which("go"):
        return False, "未找到 go 命令，无法源码重编"
    raw_version = _go_rebuild_version(item, spec)
    if not raw_version:
        return False, "无法确定最新版本号，跳过源码重编（避免装入 dev 版本）"
    version = raw_version if raw_version.startswith("v") else f"v{raw_version}"
    dest = Path(item.path or os.path.expanduser(f"~/.local/bin/{spec.bin_name}"))
    with tempfile.TemporaryDirectory(prefix=f"dotf-{spec.bin_name}-") as tmp_dir:
        tmp = Path(tmp_dir)
        repo_dir = tmp / spec.bin_name
        try:
            clone_proc = _run_cmd(
                ["git", "clone", "--depth", "1", "--branch", version, spec.git_repo, str(repo_dir)],
                timeout=120,
            )
            if clone_proc.returncode != 0 and raw_version != version:
                shutil.rmtree(repo_dir, ignore_errors=True)
                clone_proc = _run_cmd(
                    ["git", "clone", "--depth", "1", "--branch", raw_version, spec.git_repo, str(repo_dir)],
                    timeout=120,
                )
            if clone_proc.returncode != 0:
                return False, f"git clone {version} 失败: {spec.git_repo}"
            out_bin = repo_dir / spec.bin_name
            build_error = _build_go_rebuild_binary(repo_dir, out_bin, spec, version)
            if build_error:
                return False, build_error
            _atomic_install_binary(out_bin, dest)
        except Exception as exc:
            return False, f"{spec.bin_name} 重编失败: {exc}"
    return True, f"rebuilt {version} from latest source"


def _upgrade_vcpkg(item: PackageItem) -> tuple[bool, str]:
    vcpkg_dir = Path(os.path.expanduser("~/.local/vcpkg"))
    if not (vcpkg_dir / ".git").exists():
        return False, "vcpkg 目录不是 git 仓库，无法自动升级"
    try:
        pull = _run_cmd(["git", "pull", "--ff-only"], timeout=120, cwd=str(vcpkg_dir))
        if pull.returncode != 0:
            return False, "git pull --ff-only 失败"
        boot = _run_cmd(["bash", str(vcpkg_dir / "bootstrap-vcpkg.sh")], timeout=180, cwd=str(vcpkg_dir))
        if boot.returncode != 0:
            return False, "bootstrap-vcpkg.sh 失败"
    except Exception as exc:
        return False, f"vcpkg 升级失败: {exc}"
    return True, "vcpkg updated"


def _upgrade_claude_plugins(claude_bin: str) -> tuple[bool, str]:
    try:
        m_proc = _run_cmd([claude_bin, "plugin", "marketplace", "update"], timeout=60)
        if m_proc.returncode != 0:
            return False, "claude plugin marketplace update 失败"
        list_proc = _run_cmd([claude_bin, "plugin", "list"], timeout=15)
        if list_proc.returncode != 0:
            return True, "marketplace updated"
        plugins: list[str] = []
        for line in list_proc.stdout.splitlines():
            m = re.search(r"([A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+)", line)
            if m and m.group(1) not in plugins:
                plugins.append(m.group(1))
        failed_plugins: list[str] = []
        for spec in plugins:
            up = _run_cmd([claude_bin, "plugin", "update", spec], timeout=60)
            if up.returncode != 0:
                failed_plugins.append(spec)
        if failed_plugins:
            return False, f"claude plugin update 失败: {', '.join(failed_plugins)}"
    except Exception as exc:
        return False, f"claude-plugins 更新失败: {exc}"
    return True, "claude plugins updated"


def _upgrade_standalone_item(item: PackageItem) -> UpgradeResult:
    if item.name == "claude-plugins":
        claude_bin = item.path or resolve_tool_bin("claude")
        if not claude_bin:
            return UpgradeResult(item.name, "standalone", item.current, item.current, "failed", "未找到 claude")
        ok, msg = _upgrade_claude_plugins(claude_bin)
        return UpgradeResult(item.name, "standalone", item.current, item.current, "upgraded" if ok else "failed", msg)

    if item.name == "pi-packages":
        pi_bin = item.path or resolve_tool_bin("pi")
        if not pi_bin:
            return UpgradeResult(item.name, "standalone", item.current, item.current, "failed", "未找到 pi")
        try:
            proc = _run_cmd([pi_bin, "update"], timeout=180)
            ok = proc.returncode == 0
            msg = "pi packages updated" if ok else f"pi update 失败（exit {proc.returncode}）"
        except Exception as exc:
            ok, msg = False, f"pi update 失败: {exc}"
        return UpgradeResult(item.name, "standalone", item.current, item.current, "upgraded" if ok else "failed", msg)

    spec = STANDALONE_BY_MODULE.get(item.module or item.name)
    if spec is None:
        return UpgradeResult(item.name, "standalone", item.current, item.current, "skipped", "无自动升级策略")

    ok = False
    msg = ""
    if spec.upgrade_kind == "self_cmd":
        bin_path = item.path or resolve_tool_bin(spec.bin_name, spec.extra_dirs)
        if not bin_path:
            return UpgradeResult(item.name, "standalone", item.current, item.current, "failed", f"未找到 {spec.bin_name}")
        try:
            proc = _run_cmd([bin_path, *spec.upgrade_args], timeout=180)
            ok = proc.returncode == 0
            msg = f"{spec.bin_name} {' '.join(spec.upgrade_args)} 完成" if ok else f"命令失败（exit {proc.returncode}）"
        except Exception as exc:
            ok, msg = False, f"执行失败: {exc}"
    elif spec.upgrade_kind == "https_script":
        ok, msg = _run_https_script(spec.script_url, spec.script_interp, spec.script_args, spec.script_env)
    elif spec.upgrade_kind == "self_cmd_or_script":
        bin_path = item.path or resolve_tool_bin(spec.bin_name, spec.extra_dirs)
        if bin_path:
            try:
                proc = _run_cmd([bin_path, *spec.upgrade_args], timeout=180)
                if proc.returncode == 0:
                    ok, msg = True, f"{spec.bin_name} {' '.join(spec.upgrade_args)} 完成"
            except Exception:
                pass
        if not ok:
            ok, msg = _run_https_script(spec.script_url, spec.script_interp, spec.script_args, spec.script_env)
    elif spec.upgrade_kind == "aliyun_archive":
        ok, msg = _upgrade_aliyun_archive(item)
    elif spec.upgrade_kind == "ossutil_archive":
        ok, msg = _upgrade_ossutil_archive(item)
    elif spec.upgrade_kind == "aws_installer":
        ok, msg = _upgrade_aws_linux(item)
    elif spec.upgrade_kind == "go_rebuild":
        ok, msg = _upgrade_go_rebuild(item, spec)
    elif spec.upgrade_kind == "vcpkg":
        ok, msg = _upgrade_vcpkg(item)
    else:
        return UpgradeResult(item.name, "standalone", item.current, item.current, "skipped", "请手动升级")

    after = item.current
    if ok:
        bin_path = item.path or resolve_tool_bin(spec.bin_name, spec.extra_dirs)
        if bin_path:
            after = _read_local_version(bin_path, spec.version_args) or after
    return UpgradeResult(
        name=item.name,
        backend="standalone",
        before=item.current,
        after=after,
        status="upgraded" if ok else "failed",
        message=msg,
    )


def run_upgrades(
    report: CheckReport,
    items: list[PackageItem],
    *,
    dry_run: bool = False,
    continue_on_error: bool = False,
) -> UpgradeReport:
    """对过滤后的可升级项执行安全升级（dry_run 时只预览）。"""
    upgradable_items = [item for item in items if item.upgradable and item.status in ("outdated", "self-update")]
    results: list[UpgradeResult] = []
    aborted = False

    if dry_run:
        for item in upgradable_items:
            results.append(
                UpgradeResult(
                    name=item.name,
                    backend=item.backend,
                    before=item.current,
                    after=item.latest,
                    status="skipped",
                    message="dry-run preview",
                )
            )
        return UpgradeReport(check=report, results=results, dry_run=True)

    brew_bin = next((b.path for b in report.backends if b.name == "brew" and b.available), None)
    npm_bin = next((b.path for b in report.backends if b.name == "npm" and b.available), None)

    # 1. Homebrew（绝不执行裸 brew upgrade，始终传入过滤后的显式包名）
    brew_targets = [item for item in upgradable_items if item.backend == "brew" and not is_excluded_brew_package(item.name)]
    if brew_targets and brew_bin:
        for kind, flag in (("formula", "--formula"), ("cask", "--cask")):
            group = [item for item in brew_targets if (item.brew_kind or "formula") == kind]
            if not group:
                continue
            names = [item.name for item in group]
            try:
                proc = _run_cmd(
                    [brew_bin, "upgrade", flag, *names],
                    timeout=300,
                    env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
                )
                if proc.returncode == 0:
                    for item in group:
                        results.append(
                            UpgradeResult(
                                name=item.name,
                                backend="brew",
                                before=item.current,
                                after=item.latest,
                                status="upgraded",
                                message="brew upgraded",
                            )
                        )
                    continue
            except Exception:
                pass
            # 批量失败时逐个回退，避免单个失败掩盖其他结果
            for item in group:
                if aborted:
                    results.append(
                        UpgradeResult(item.name, "brew", item.current, item.current, "skipped", "fail-fast")
                    )
                    continue
                try:
                    single = _run_cmd(
                        [brew_bin, "upgrade", flag, item.name],
                        timeout=180,
                        env={"HOMEBREW_NO_AUTO_UPDATE": "1"},
                    )
                    if single.returncode == 0:
                        results.append(
                            UpgradeResult(item.name, "brew", item.current, item.latest, "upgraded", "brew upgraded")
                        )
                    else:
                        results.append(
                            UpgradeResult(item.name, "brew", item.current, item.current, "failed", f"brew upgrade 失败（exit {single.returncode}）")
                        )
                        if not continue_on_error:
                            aborted = True
                except Exception as exc:
                    results.append(
                        UpgradeResult(item.name, "brew", item.current, item.current, "failed", f"brew upgrade 失败: {exc}")
                    )
                    if not continue_on_error:
                        aborted = True

    # 2. npm 全局包
    npm_targets = [item for item in upgradable_items if item.backend == "npm" and item.name not in NPM_EXCLUDED_PACKAGES and item.name not in NPM_PINNED_PACKAGES]
    npm_any_ok = False
    if npm_targets and npm_bin:
        for item in npm_targets:
            if aborted:
                results.append(
                    UpgradeResult(item.name, "npm", item.current, item.current, "skipped", "fail-fast")
                )
                continue
            reg = NPM_PACKAGE_REGISTRIES.get(item.name)
            cmd = [npm_bin, "install", "-g", f"{item.name}@latest"]
            if reg:
                cmd.extend(["--registry", reg])
            ok = False
            msg = ""
            try:
                proc = _run_cmd(cmd, timeout=180)
                if proc.returncode == 0:
                    ok = True
                    msg = "npm upgraded"
                elif reg is None and item.name in NPM_OFFICIAL_FALLBACK_PACKAGES:
                    fb = _run_cmd(
                        [npm_bin, "install", "-g", f"{item.name}@latest", "--registry", NPM_OFFICIAL_REGISTRY],
                        timeout=180,
                    )
                    if fb.returncode == 0:
                        ok = True
                        msg = "npm upgraded (official registry)"
                    else:
                        msg = f"npm install 失败（exit {fb.returncode}）"
                else:
                    msg = f"npm install 失败（exit {proc.returncode}）"
            except Exception as exc:
                msg = f"npm install 失败: {exc}"
            if ok:
                npm_any_ok = True
            elif not continue_on_error:
                aborted = True
            results.append(
                UpgradeResult(
                    name=item.name,
                    backend="npm",
                    before=item.current,
                    after=item.latest if ok else item.current,
                    status="upgraded" if ok else "failed",
                    message=msg,
                )
            )
        if npm_any_ok and shutil.which("mise"):
            try:
                _run_cmd(["mise", "reshim"], timeout=10)
            except Exception:
                pass

    # 3. standalone 工具
    for item in upgradable_items:
        if item.backend == "standalone":
            if aborted:
                results.append(
                    UpgradeResult(item.name, "standalone", item.current, item.current, "skipped", "fail-fast")
                )
                continue
            res = _upgrade_standalone_item(item)
            results.append(res)
            if res.status == "failed" and not continue_on_error:
                aborted = True

    return UpgradeReport(check=report, results=results, dry_run=False)
