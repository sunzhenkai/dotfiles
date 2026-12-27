"""Offline unit tests for dotf_core.packages."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from dotf_core import packages


def _cp(argv: list[str], rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, rc, stdout, stderr)


def test_sdk_brew_exclusions() -> None:
    excluded = [
        "mise",
        "openjdk@17",
        "openjdk",
        "python@3.13",
        "python3",
        "node",
        "node@22",
        "go",
        "ruby@3.3",
        "gcc",
        "gcc@14",
        "llvm",
        "cmake",
        "homebrew/cask/temurin@21",
        "zulu@17",
        "rustup",
        "perl",
    ]
    for name in excluded:
        assert packages.is_excluded_brew_package(name) is True, name

    allowed = [
        "ripgrep",
        "neovim",
        "git-delta",
        "anomalyco/tap/opencode-v2",
        "ghostty",
        "tmux",
        "fzf",
        "bat",
        "yazi",
        "k9s",
    ]
    for name in allowed:
        assert packages.is_excluded_brew_package(name) is False, name


def test_version_extraction_and_comparison() -> None:
    assert packages.extract_version("v0.7.1") == "0.7.1"
    assert packages.extract_version("omp/19.3.0") == "19.3.0"
    assert packages.extract_version("senv v0.1.79 (built at 2026-11-26)") == "0.1.79"
    assert packages.extract_version("v0.1.14-1-g688cd02") == "0.1.14-1-g688cd02"
    assert packages.extract_version("2.1.45 (Claude Code)") == "2.1.45"

    assert packages.compare_versions("0.1.14-1-g688cd02", "0.1.14") > 0
    assert packages.compare_versions("0.1.14-1-g688cd02", "0.1.15") < 0
    assert packages.compare_versions("1.0.0-rc.1", "1.0.0") < 0
    assert packages.compare_versions("1.5.20", "1.5.20") == 0
    assert packages.compare_versions("1.5.19", "1.5.20") < 0


def test_macos_brew_npm_deduplication_and_sdk_exclusion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    brew_prefix = tmp_path / "homebrew"
    brew_bin = brew_prefix / "bin" / "brew"
    brew_bin.parent.mkdir(parents=True)
    brew_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    brew_bin.chmod(0o755)

    npm_prefix = tmp_path / "npm-global"
    npm_bin = npm_prefix / "bin" / "npm"
    npm_bin.parent.mkdir(parents=True)
    npm_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    npm_bin.chmod(0o755)

    codex_bin = brew_prefix / "bin" / "codex"
    codex_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    codex_bin.chmod(0o755)

    opencode_bin = brew_prefix / "bin" / "opencode"
    opencode_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    opencode_bin.chmod(0o755)

    pi_bin = npm_prefix / "bin" / "pi"
    pi_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    pi_bin.chmod(0o755)

    claude_bin = tmp_path / "local" / "bin" / "claude"
    claude_bin.parent.mkdir(parents=True)
    claude_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    claude_bin.chmod(0o755)

    def fake_run(argv: list[str], **kwargs):
        if argv == [str(brew_bin), "--prefix"]:
            return _cp(argv, 0, str(brew_prefix))
        if argv == [str(brew_bin), "update", "--quiet"]:
            return _cp(argv, 0, "")
        if argv == [str(brew_bin), "outdated", "--json=v2"]:
            return _cp(
                argv,
                0,
                json.dumps(
                    {
                        "formulae": [
                            {"name": "ripgrep", "installed_versions": ["14.0.0"], "current_version": "14.1.0"},
                            {"name": "mise", "installed_versions": ["2025.1.0"], "current_version": "2025.2.0"},
                            {"name": "python@3.13", "installed_versions": ["3.13.1"], "current_version": "3.13.2"},
                        ],
                        "casks": [
                            {"name": "ghostty", "installed_versions": ["1.0.0"], "current_version": "1.1.0"},
                        ],
                    }
                ),
            )
        if argv == [str(brew_bin), "list", "--formula", "--versions"]:
            return _cp(
                argv,
                0,
                "\n".join(
                    [
                        "ripgrep 14.0.0",
                        "mise 2025.1.0",
                        "python@3.13 3.13.1",
                        "openjdk@17 17.0.14",
                        "codex 0.1.0",
                        "anomalyco/tap/opencode-v2 2.4.2",
                    ]
                ),
            )
        if argv == [str(brew_bin), "list", "--cask", "--versions"]:
            return _cp(argv, 0, "ghostty 1.0.0\ntemurin@21 21.0.5")
        if argv == [str(npm_bin), "prefix", "-g"]:
            return _cp(argv, 0, str(npm_prefix))
        if argv == [str(npm_bin), "ls", "-g", "--depth=0", "--json"]:
            return _cp(
                argv,
                0,
                json.dumps(
                    {
                        "dependencies": {
                            "npm": {"version": "10.9.0"},
                            "docsify-cli": {"version": "5.0.0-rc.4"},
                            "@earendil-works/pi-coding-agent": {"version": "1.0.0"},
                        }
                    }
                ),
            )
        if argv[:3] == [str(npm_bin), "view", "@earendil-works/pi-coding-agent"]:
            return _cp(argv, 0, "1.2.0")
        if argv == [str(claude_bin), "--version"]:
            return _cp(argv, 0, "2.1.40 (Claude Code)")
        return _cp(argv, 1, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run)
    monkeypatch.setattr(packages.mod_registry, "detect_os", lambda: "darwin")
    monkeypatch.setattr(packages, "resolve_brew", lambda: (str(brew_bin), str(brew_prefix)))
    monkeypatch.setattr(packages, "resolve_npm", lambda: (str(npm_bin), str(npm_prefix)))
    monkeypatch.setattr(packages, "detect_system_pm", lambda: None)
    monkeypatch.setattr(
        packages,
        "resolve_tool_bin",
        lambda name, extra_dirs=(): {
            "codex": str(codex_bin),
            "opencode": str(opencode_bin),
            "pi": str(pi_bin),
            "claude": str(claude_bin),
        }.get(name),
    )
    monkeypatch.setattr(
        packages,
        "_http_get_text",
        lambda url, timeout=10: "2.1.45" if "claude-code-releases" in url else "",
    )

    report = packages.check_packages(offline=False)
    assert report.os_id == "darwin"

    excluded_names = {e.name for e in report.excluded}
    assert {"mise", "python@3.13", "openjdk@17", "temurin@21", "npm"} <= excluded_names

    item_keys = {(i.backend, i.name) for i in report.items}
    assert ("brew", "ripgrep") in item_keys
    assert ("brew", "ghostty") in item_keys
    assert ("npm", "docsify-cli") in item_keys
    assert ("npm", "@earendil-works/pi-coding-agent") in item_keys
    assert ("standalone", "claude-code") in item_keys
    # 去重：已由 brew/npm 托管的不在 standalone 重复出现
    assert ("standalone", "codex") not in item_keys
    assert ("standalone", "opencode") not in item_keys
    assert ("standalone", "pi") not in item_keys

    docsify = next(i for i in report.items if i.name == "docsify-cli")
    assert docsify.status == "pinned"
    assert docsify.upgradable is False

    claude_item = next(i for i in report.items if i.name == "claude-code")
    assert claude_item.status == "outdated"
    assert claude_item.latest == "2.1.45"


def test_arch_linux_system_managed_and_stale_mise_shim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mise_shim_npm = tmp_path / ".local" / "share" / "mise" / "shims" / "npm"
    mise_shim_npm.parent.mkdir(parents=True)
    mise_shim_npm.write_text("#!/bin/sh\n", encoding="utf-8")
    mise_shim_npm.chmod(0o755)

    delta_bin = tmp_path / "usr" / "bin" / "delta"
    delta_bin.parent.mkdir(parents=True)
    delta_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    delta_bin.chmod(0o755)

    nm_pkg = tmp_path / "usr" / "lib" / "node_modules" / "@opencode" / "cli"
    nm_pkg.mkdir(parents=True)
    (nm_pkg / "package.json").write_text(json.dumps({"name": "@opencode/cli", "version": "2.4.2"}), encoding="utf-8")
    opencode_real = nm_pkg / "bin" / "opencode.exe"
    opencode_real.parent.mkdir(parents=True)
    opencode_real.write_text("#!/bin/sh\n", encoding="utf-8")
    opencode_real.chmod(0o555)
    nm_pkg.chmod(0o555)

    senv_bin = tmp_path / ".local" / "bin" / "senv"
    senv_bin.parent.mkdir(parents=True)
    senv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    senv_bin.chmod(0o755)

    def fake_run(argv: list[str], **kwargs):
        if argv == ["mise", "which", "npm"]:
            return _cp(argv, 1, "", "not installed")
        if argv == ["pacman", "-Qo", str(delta_bin)]:
            return _cp(argv, 0, f"{delta_bin} is owned by git-delta 0.19.2-2\n")
        if argv == ["pacman", "-Qo", str(opencode_real)]:
            return _cp(argv, 1, "", "error: No package owns")
        if argv == ["pacman", "-Qu"]:
            return _cp(argv, 0, "git-delta 0.19.2-2 -> 0.19.3-1\n")
        if argv == [str(delta_bin), "--version"]:
            return _cp(argv, 0, "delta 0.19.2\n")
        if argv == [str(senv_bin), "version"]:
            return _cp(argv, 0, "senv v0.1.79 (built at 2026-11-26)\n")
        return _cp(argv, 1, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run)
    monkeypatch.setattr(packages.mod_registry, "detect_os", lambda: "arch")
    monkeypatch.setattr(packages, "resolve_brew", lambda: (None, None))
    monkeypatch.setattr(packages, "detect_system_pm", lambda: "pacman")
    # _resolve_executable 在 which 命中失效 shim 后仍会扫 PATH / extra_dirs；
    # 必须隔离宿主 HOME 与 PATH，否则 Ubuntu/nvm 上的真实 npm 会漏进本测试。
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(mise_shim_npm.parent))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("MISE_DATA_DIR", raising=False)
    monkeypatch.setattr(packages.shutil, "which", lambda name: str(mise_shim_npm) if name == "npm" else ("/usr/bin/mise" if name == "mise" else None))

    npm_bin, _ = packages.resolve_npm()
    assert npm_bin is None  # 失效 shim 不被误判为可用

    monkeypatch.setattr(
        packages,
        "resolve_tool_bin",
        lambda name, extra_dirs=(): {
            "delta": str(delta_bin),
            "opencode": str(opencode_real),
            "senv": str(senv_bin),
        }.get(name),
    )
    monkeypatch.setattr(packages, "_fetch_github_latest", lambda repo, allow_tag_fallback=True: "0.1.80" if repo == "solo-kingdom/senv" else None)

    report = packages.check_packages(offline=False)
    assert report.os_id == "arch"
    brew_info = next(b for b in report.backends if b.name == "brew")
    npm_info = next(b for b in report.backends if b.name == "npm")
    assert brew_info.available is False
    assert npm_info.available is False

    delta_item = next(i for i in report.items if i.name == "delta")
    assert delta_item.status == "system-managed"
    assert delta_item.upgradable is False
    assert delta_item.latest == "0.19.3-1"
    assert delta_item.upgrade_hint == "sudo pacman -S git-delta"

    opencode_item = next(i for i in report.items if i.name == "opencode")
    assert opencode_item.status == "system-managed"
    assert opencode_item.current == "2.4.2"
    assert opencode_item.upgradable is False

    senv_item = next(i for i in report.items if i.name == "senv")
    assert senv_item.status == "outdated"
    assert senv_item.current == "0.1.79"
    assert senv_item.latest == "0.1.80"
    assert senv_item.upgradable is True

    # 还原权限以便 pytest tmp_path 清理
    nm_pkg.chmod(0o755)


def test_stale_mise_shim_falls_through_to_later_path_npm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    shim_dir = home / ".local" / "share" / "mise" / "shims"
    shim_dir.mkdir(parents=True)
    shim_npm = shim_dir / "npm"
    shim_npm.write_text("#!/bin/sh\n", encoding="utf-8")
    shim_npm.chmod(0o755)

    real_dir = tmp_path / "real-bin"
    real_dir.mkdir()
    real_npm = real_dir / "npm"
    real_npm.write_text("#!/bin/sh\n", encoding="utf-8")
    real_npm.chmod(0o755)
    mise_bin = real_dir / "mise"
    mise_bin.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    mise_bin.chmod(0o755)

    npm_prefix = tmp_path / "npm-prefix"
    npm_prefix.mkdir()

    def fake_run(argv: list[str], **kwargs):
        if argv == ["mise", "which", "npm"]:
            return _cp(argv, 1, "", "not installed")
        if argv == [str(real_npm), "prefix", "-g"]:
            return _cp(argv, 0, f"{npm_prefix}\n")
        return _cp(argv, 1, "")

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{real_dir}")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("MISE_DATA_DIR", raising=False)
    monkeypatch.setattr(packages, "_run_cmd", fake_run)

    npm_bin, prefix = packages.resolve_npm()
    assert npm_bin == str(real_npm)
    assert prefix == str(npm_prefix)


def test_brew_upgrade_never_runs_bare_and_npm_uses_mirror_and_reshim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs):
        calls.append(argv)
        return _cp(argv, 0, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run)
    monkeypatch.setattr(packages.shutil, "which", lambda name: "/usr/bin/mise" if name == "mise" else None)

    report = packages.CheckReport(
        os_id="darwin",
        backends=[
            packages.BackendInfo("brew", True, "/opt/homebrew/bin/brew", "/opt/homebrew"),
            packages.BackendInfo("npm", True, "/usr/local/bin/npm", "/usr/local"),
            packages.BackendInfo("standalone", True),
        ],
    )
    items = [
        packages.PackageItem("ripgrep", "brew", "14.0.0", "14.1.0", "outdated", True, brew_kind="formula"),
        packages.PackageItem("ghostty", "brew", "1.0.0", "1.1.0", "outdated", True, brew_kind="cask"),
        packages.PackageItem("mise", "brew", "2025.1.0", "2025.2.0", "outdated", True, brew_kind="formula"),
        packages.PackageItem("dingtalk-workspace-cli", "npm", "1.0.0", "1.1.0", "outdated", True),
    ]

    up_report = packages.run_upgrades(report, items, dry_run=False)
    assert up_report.summary()["upgraded"] == 3

    assert ["/opt/homebrew/bin/brew", "upgrade", "--formula", "ripgrep"] in calls
    assert ["/opt/homebrew/bin/brew", "upgrade", "--cask", "ghostty"] in calls
    assert not any(c == ["/opt/homebrew/bin/brew", "upgrade"] for c in calls)
    assert all("mise" not in c for c in calls if "brew" in c[0])
    assert [
        "/usr/local/bin/npm",
        "install",
        "-g",
        "dingtalk-workspace-cli@latest",
        "--registry",
        "https://registry.npmmirror.com",
    ] in calls
    assert ["mise", "reshim"] in calls


def test_https_script_guard_rejects_http_and_html(monkeypatch: pytest.MonkeyPatch) -> None:
    ok, msg = packages._run_https_script("http://example.com/install.sh", "bash")
    assert ok is False
    assert "https" in msg

    def fake_download_html(url: str, dest: Path, timeout: int = 120) -> None:
        dest.write_text("<html><body>blocked</body></html>", encoding="utf-8")

    monkeypatch.setattr(packages, "_download_file", fake_download_html)
    ok2, msg2 = packages._run_https_script("https://example.com/install.sh", "bash")
    assert ok2 is False
    assert "#!" in msg2


def test_go_rebuild_failure_preserves_existing_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_path = tmp_path / "senv"
    bin_path.write_text("original-binary", encoding="utf-8")
    bin_path.chmod(0o755)

    monkeypatch.setattr(packages.shutil, "which", lambda name: "/usr/bin/go" if name == "go" else None)
    monkeypatch.setattr(packages, "_run_cmd", lambda argv, **kwargs: _cp(argv, 1, "", "build error"))

    spec = packages.STANDALONE_BY_MODULE["senv"]
    item = packages.PackageItem("senv", "standalone", "0.1.79", "0.1.80", "outdated", True, module="senv", path=str(bin_path))
    ok, _ = packages._upgrade_go_rebuild(item, spec)
    assert ok is False
    assert bin_path.read_text(encoding="utf-8") == "original-binary"


def test_go_rebuild_uses_make_build_with_injected_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "bin" / "senv"
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs):
        calls.append(argv)
        if argv[:2] == ["git", "clone"]:
            repo_dir = Path(argv[-1])
            repo_dir.mkdir(parents=True)
            (repo_dir / "Makefile").write_text("build:\n", encoding="utf-8")
            return _cp(argv, 0)
        if argv[0] == "/usr/bin/make":
            out_bin = Path(kwargs["cwd"]) / "senv"
            out_bin.write_text("built-with-make", encoding="utf-8")
            return _cp(argv, 0)
        return _cp(argv, 1, "", "unexpected")

    monkeypatch.setattr(
        packages.shutil,
        "which",
        lambda name: {"go": "/usr/bin/go", "make": "/usr/bin/make"}.get(name),
    )
    monkeypatch.setattr(packages, "_run_cmd", fake_run)

    spec = packages.STANDALONE_BY_MODULE["senv"]
    assert spec.go_version_var == "github.com/wii/senv/cmd.Version"
    item = packages.PackageItem("senv", "standalone", "0.1.82", "0.1.83", "outdated", True, module="senv", path=str(dest))

    ok, msg = packages._upgrade_go_rebuild(item, spec)

    assert ok is True
    assert "v0.1.83" in msg
    assert dest.read_text(encoding="utf-8") == "built-with-make"
    assert ["/usr/bin/make", "build", "VERSION=v0.1.83"] in calls
    # make 成功后不再执行裸 go build
    assert not any(argv[:2] == ["go", "build"] for argv in calls)


def test_go_rebuild_fallback_go_build_injects_ldflags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dest = tmp_path / "bin" / "grepom"
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs):
        calls.append(argv)
        if argv[:2] == ["git", "clone"]:
            repo_dir = Path(argv[-1])
            repo_dir.mkdir(parents=True)
            return _cp(argv, 0)
        if argv[:2] == ["go", "build"]:
            out_bin = Path(argv[argv.index("-o") + 1])
            out_bin.write_text("built-with-go", encoding="utf-8")
            return _cp(argv, 0)
        return _cp(argv, 1, "", "unexpected")

    # make 不可用 → 回退 go build
    monkeypatch.setattr(packages.shutil, "which", lambda name: "/usr/bin/go" if name == "go" else None)
    monkeypatch.setattr(packages, "_run_cmd", fake_run)

    spec = packages.STANDALONE_BY_MODULE["grepom"]
    item = packages.PackageItem("grepom", "standalone", "0.1.14", "0.1.15", "outdated", True, module="grepom", path=str(dest))

    ok, msg = packages._upgrade_go_rebuild(item, spec)

    assert ok is True
    assert "v0.1.15" in msg
    assert dest.read_text(encoding="utf-8") == "built-with-go"
    build_cmd = next(argv for argv in calls if argv[:2] == ["go", "build"])
    assert "-ldflags" in build_cmd
    ldflags = build_cmd[build_cmd.index("-ldflags") + 1]
    assert "-X github.com/wii/grepom/cmd.Version=v0.1.15" in ldflags


def test_go_rebuild_without_version_keeps_existing_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_path = tmp_path / "senv"
    bin_path.write_text("original-binary", encoding="utf-8")
    bin_path.chmod(0o755)
    calls: list[list[str]] = []

    monkeypatch.setattr(packages.shutil, "which", lambda name: "/usr/bin/go" if name == "go" else None)
    monkeypatch.setattr(packages, "_fetch_github_latest", lambda *args, **kwargs: None)

    def fake_run(argv: list[str], **kwargs):
        calls.append(argv)
        return _cp(argv, 0)

    monkeypatch.setattr(packages, "_run_cmd", fake_run)

    spec = packages.STANDALONE_BY_MODULE["senv"]
    item = packages.PackageItem("senv", "standalone", None, None, "error", False, module="senv", path=str(bin_path))

    ok, msg = packages._upgrade_go_rebuild(item, spec)

    assert ok is False
    assert "版本" in msg
    assert bin_path.read_text(encoding="utf-8") == "original-binary"
    # 版本未知时不克隆、不构建，避免装入 dev 版本
    assert calls == []


@pytest.mark.parametrize("target", ["sdk", "golang", "cpp-dev", "system", "mise", "python@3.13", "openjdk@17"])
def test_explicit_excluded_targets_raise(target: str) -> None:
    report = packages.CheckReport(os_id="linux")
    with pytest.raises(packages.ExcludedTargetError):
        packages.validate_and_filter_targets(report, [target])


def test_kimi_code_spec_and_remote_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = packages.STANDALONE_BY_MODULE["kimi-code"]
    assert spec.check_kind == "url_text"
    assert spec.check_target == "https://code.kimi.com/kimi-code/latest"
    assert spec.upgrade_kind == "self_cmd_or_script"
    assert spec.upgrade_args == ("upgrade", "--yes")
    assert ("KIMI_NO_MODIFY_PATH", "1") in spec.script_env

    monkeypatch.setattr(
        packages,
        "_http_get_text",
        lambda url, timeout=10: "2.8.1\n" if url == "https://code.kimi.com/kimi-code/latest" else "",
    )
    assert packages._probe_standalone_remote(spec, "2.7.2") == ("2.8.1", "outdated", True, None)
    assert packages._probe_standalone_remote(spec, "2.8.1") == ("2.8.1", "up-to-date", False, None)


def test_kimi_code_upgrade_self_cmd_and_script_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kimi_bin = tmp_path / "kimi"
    kimi_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    kimi_bin.chmod(0o755)
    spec = packages.STANDALONE_BY_MODULE["kimi-code"]
    item = packages.PackageItem(
        name="kimi-code",
        backend="standalone",
        current="2.7.2",
        latest="2.8.1",
        status="outdated",
        upgradable=True,
        module="kimi-code",
        path=str(kimi_bin),
    )

    cmd_calls: list[list[str]] = []
    script_calls: list[tuple[str, str, tuple[str, ...], tuple[tuple[str, str], ...]]] = []

    def fake_run_ok(argv: list[str], **kwargs):
        cmd_calls.append(argv)
        if argv == [str(kimi_bin), "--version"]:
            return _cp(argv, 0, "2.8.1\n")
        return _cp(argv, 0, "ok\n")

    monkeypatch.setattr(packages, "_run_cmd", fake_run_ok)
    monkeypatch.setattr(
        packages,
        "_run_https_script",
        lambda url, interp, args, env_pairs: (script_calls.append((url, interp, args, env_pairs)) or True, "ok"),
    )
    res_ok = packages._upgrade_standalone_item(item)
    assert res_ok.status == "upgraded"
    assert res_ok.after == "2.8.1"
    assert cmd_calls[0] == [str(kimi_bin), "upgrade", "--yes"]
    assert script_calls == []

    # self_cmd 失败时回退官方脚本并透传 KIMI_NO_MODIFY_PATH=1
    def fake_run_fail(argv: list[str], **kwargs):
        if argv == [str(kimi_bin), "upgrade", "--yes"]:
            return _cp(argv, 1, "", "upgrade failed")
        if argv == [str(kimi_bin), "--version"]:
            return _cp(argv, 0, "2.8.1\n")
        return _cp(argv, 1, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run_fail)
    res_fb = packages._upgrade_standalone_item(item)
    assert res_fb.status == "upgraded"
    assert script_calls == [
        ("https://code.kimi.com/kimi-code/install.sh", "bash", (), (("KIMI_NO_MODIFY_PATH", "1"),))
    ]


def test_unknown_current_is_not_reported_up_to_date(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = packages.STANDALONE_BY_MODULE["mdserve"]
    monkeypatch.setattr(
        packages, "_fetch_github_latest", lambda repo, allow_tag_fallback=True: "0.2.0"
    )

    for current in (None, ""):
        latest, status, upgradable, reason = packages._probe_standalone_remote(spec, current)
        assert latest == "0.2.0"
        assert status == "unknown"
        assert upgradable is False
        assert "unreadable" in (reason or "")

    # 有可信 current 时保持原判定
    latest, status, upgradable, reason = packages._probe_standalone_remote(spec, "0.1.0")
    assert (latest, status, upgradable) == ("0.2.0", "outdated", True)
    assert reason is None

    latest, status, upgradable, reason = packages._probe_standalone_remote(spec, "0.2.0")
    assert (latest, status, upgradable) == ("0.2.0", "up-to-date", False)


def test_brew_dual_install_reports_path_standalone_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    brew_prefix = tmp_path / "homebrew"
    brew_bin = brew_prefix / "bin" / "brew"
    brew_bin.parent.mkdir(parents=True)
    brew_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    brew_bin.chmod(0o755)

    mdserve_bin = tmp_path / ".local" / "bin" / "mdserve"
    mdserve_bin.parent.mkdir(parents=True)
    mdserve_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    mdserve_bin.chmod(0o755)

    def fake_run(argv: list[str], **kwargs):
        if argv == [str(brew_bin), "--prefix"]:
            return _cp(argv, 0, str(brew_prefix))
        if argv == [str(brew_bin), "update", "--quiet"]:
            return _cp(argv, 0, "")
        if argv == [str(brew_bin), "outdated", "--json=v2"]:
            return _cp(argv, 0, json.dumps({"formulae": [], "casks": []}))
        if argv == [str(brew_bin), "list", "--formula", "--versions"]:
            return _cp(argv, 0, "mdserve 0.1.0\n")
        if argv == [str(brew_bin), "list", "--cask", "--versions"]:
            return _cp(argv, 0, "")
        if argv == [str(mdserve_bin), "version"]:
            # 旧版构建的 2026-04 伪版本：extract_version 无法解析
            return _cp(argv, 0, "2026-04\n")
        return _cp(argv, 1, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run)
    monkeypatch.setattr(packages.mod_registry, "detect_os", lambda: "darwin")
    monkeypatch.setattr(packages, "resolve_brew", lambda: (str(brew_bin), str(brew_prefix)))
    monkeypatch.setattr(packages, "resolve_npm", lambda: (None, None))
    monkeypatch.setattr(packages, "detect_system_pm", lambda: None)
    monkeypatch.setattr(
        packages,
        "resolve_tool_bin",
        lambda name, extra_dirs=(): str(mdserve_bin) if name == "mdserve" else None,
    )
    monkeypatch.setattr(
        packages,
        "_fetch_github_latest",
        lambda repo, allow_tag_fallback=True: "0.2.0" if repo == "sunzhenkai/mdserve" else None,
    )

    report = packages.check_packages(offline=False)
    mdserve_items = [item for item in report.items if item.name == "mdserve"]
    assert len(mdserve_items) == 1

    item = mdserve_items[0]
    assert item.backend == "standalone"
    assert item.current is None
    assert item.latest == "0.2.0"
    assert item.status == "unknown"
    assert item.upgradable is False
    assert item.path == str(mdserve_bin)
    assert "shadowed" in (item.reason or "")
    assert report.summary()["unknown"] == 1


def test_offline_unknown_current_is_flagged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mdserve_bin = tmp_path / ".local" / "bin" / "mdserve"
    mdserve_bin.parent.mkdir(parents=True)
    mdserve_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    mdserve_bin.chmod(0o755)

    monkeypatch.setattr(packages, "resolve_brew", lambda: (None, None))
    monkeypatch.setattr(packages, "resolve_npm", lambda: (None, None))
    monkeypatch.setattr(packages, "detect_system_pm", lambda: None)
    monkeypatch.setattr(
        packages,
        "resolve_tool_bin",
        lambda name, extra_dirs=(): str(mdserve_bin) if name == "mdserve" else None,
    )
    monkeypatch.setattr(
        packages,
        "_run_cmd",
        lambda argv, **kwargs: _cp(argv, 0, "2026-04\n")
        if argv == [str(mdserve_bin), "version"]
        else _cp(argv, 1, ""),
    )

    report = packages.check_packages(offline=True)
    item = next(i for i in report.items if i.name == "mdserve")
    assert item.status == "unknown"
    assert item.upgradable is False
    assert "offline" in (item.reason or "")


def test_codex_target_includes_codex_acp_even_when_codex_is_brew(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    brew_prefix = tmp_path / "brew"
    brew_bin = brew_prefix / "bin" / "brew"
    brew_bin.parent.mkdir(parents=True)
    brew_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    brew_bin.chmod(0o755)

    codex_bin = brew_prefix / "bin" / "codex"
    codex_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    codex_bin.chmod(0o755)

    npm_prefix = tmp_path / "npm-global"
    npm_bin = npm_prefix / "bin" / "npm"
    npm_bin.parent.mkdir(parents=True)
    npm_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    npm_bin.chmod(0o755)

    def fake_run(argv: list[str], **kwargs):
        if argv == [str(brew_bin), "--prefix"]:
            return _cp(argv, 0, str(brew_prefix))
        if argv == [str(brew_bin), "update", "--quiet"]:
            return _cp(argv, 0, "")
        if argv == [str(brew_bin), "outdated", "--json=v2"]:
            return _cp(argv, 0, json.dumps({"formulae": [], "casks": []}))
        if argv == [str(brew_bin), "list", "--formula", "--versions"]:
            return _cp(argv, 0, "codex 0.179.0\n")
        if argv == [str(brew_bin), "list", "--cask", "--versions"]:
            return _cp(argv, 0, "")
        if argv == [str(npm_bin), "ls", "-g", "--depth=0", "--json"]:
            return _cp(
                argv,
                0,
                json.dumps(
                    {
                        "dependencies": {
                            "@agentclientprotocol/codex-acp": {"version": "2.16.0"},
                        }
                    }
                ),
            )
        if argv == [str(npm_bin), "view", "@agentclientprotocol/codex-acp", "version"]:
            return _cp(argv, 0, "2.17.0\n")
        return _cp(argv, 1, "")

    monkeypatch.setattr(packages, "_run_cmd", fake_run)
    monkeypatch.setattr(packages.mod_registry, "detect_os", lambda: "darwin")
    monkeypatch.setattr(packages, "resolve_brew", lambda: (str(brew_bin), str(brew_prefix)))
    monkeypatch.setattr(packages, "resolve_npm", lambda: (str(npm_bin), str(npm_prefix)))
    monkeypatch.setattr(packages, "detect_system_pm", lambda: None)
    monkeypatch.setattr(
        packages,
        "resolve_tool_bin",
        lambda name, extra_dirs=(): str(codex_bin) if name == "codex" else None,
    )

    report = packages.check_packages(offline=False, targets=["codex"])
    matched, unmatched = packages.validate_and_filter_targets(report, ["codex"])
    assert not unmatched
    names = {(i.backend, i.name, i.module) for i in matched}
    assert ("brew", "codex", "codex") in names
    assert ("npm", "@agentclientprotocol/codex-acp", "codex") in names

    acp_item = next(i for i in matched if i.name == "@agentclientprotocol/codex-acp")
    assert acp_item.status == "outdated"
    assert acp_item.upgradable is True

    acp_only, acp_unmatched = packages.validate_and_filter_targets(report, ["codex-acp"])
    assert not acp_unmatched
    assert [i.name for i in acp_only] == ["@agentclientprotocol/codex-acp"]
