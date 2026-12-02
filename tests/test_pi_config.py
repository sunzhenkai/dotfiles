"""Pi settings 目录级 merge：packages 并集、退役包剔除、本机偏好保留。"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from dotf_core import config_handler  # noqa: E402
from dotf_core.config_audit import audit_module  # noqa: E402
from dotf_core.config_deploy import deconfig_owned  # noqa: E402
from dotf_core.config_producers import (  # noqa: E402
    pi_settings_merge as merge,
    pi_web_search_merge,
)
from dotf_core.registry import find_module, load_registry  # noqa: E402

VENDOR = ROOT / "agents" / "vendors" / "pi"
VENDOR_SETTINGS = VENDOR / "settings.json"
VENDOR_WEB_SEARCH = VENDOR / "web-search.json"


def _vendor() -> dict:
    return json.loads(VENDOR_SETTINGS.read_text(encoding="utf-8"))


def test_vendor_declares_no_provider_model_or_secret() -> None:
    vendor = _vendor()
    assert "defaultModel" not in vendor
    assert "defaultProvider" not in vendor
    assert "theme" not in vendor
    text = VENDOR_SETTINGS.read_text(encoding="utf-8")
    assert not re.search(r"\bsk-[A-Za-z0-9]{8,}\b", text)
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)


def test_vendor_packages_are_declared_defaults() -> None:
    packages = _vendor()["packages"]
    assert packages[0] == "npm:pi-goal-x"
    # 2026-11-06：MCP 改回 Pi 内置扩展，pi-mcp-adapter 退役
    assert "npm:pi-mcp-adapter" not in packages
    assert "npm:pi-powerline-footer" in packages
    assert "npm:pi-agent-extensions" not in packages
    assert "npm:pi-subagents" in packages
    assert "npm:@virdis/subagents" not in packages
    # 2026-09-27 扩容：目标管理换 pi-goal-x，新增上下文/可观测/todo/护栏等
    assert "npm:pi-goal-x" in packages
    assert "npm:@ogulcancelik/pi-goal" not in packages
    assert "npm:billion-context" in packages
    assert "npm:@langfuse/pi-observability-plugin" in packages
    assert "npm:@juicesharp/rpiv-todo" in packages
    assert "npm:pi-lens" in packages
    assert "npm:@gotgenes/pi-permission-system" in packages
    assert "npm:@plannotator/pi-extension" in packages
    assert "npm:@dietrichgebert/ponytail" in packages
    assert "npm:@ff-labs/pi-fff" in packages
    # 2026-11-06 扩容：provider 原生搜索、并行侧对话、记忆、worktree 管理
    assert "npm:pi-web-search" in packages
    assert "npm:pi-btw" in packages
    assert "npm:pi-memory" in packages
    assert "npm:@narumitw/pi-worktree" in packages


def test_web_search_packages_ordered_so_provider_native_wins() -> None:
    # pi-web-access 与 pi-web-search 共存：前者通过 web-search.json 改名为
    # web_search_access，后者注册 web_search；仍保持 pi-web-search 在后。
    packages = _vendor()["packages"]
    assert packages.index("npm:pi-web-search") > packages.index("npm:pi-web-access")


def test_vendor_display_settings_are_compact() -> None:
    vendor = _vendor()
    assert vendor["quietStartup"] is True
    assert vendor["hideThinkingBlock"] is True
    assert vendor["collapseChangelog"] is True
    assert vendor["outputPad"] == 0


def test_vendor_powerline_shows_tokens_and_cache_hit_rate() -> None:
    powerline = _vendor()["powerline"]
    assert powerline["preset"] == "full"
    assert powerline["cache_read"]["format"] == "both"


def test_merge_preserves_local_preferences_and_unions_packages() -> None:
    existing = {
        "defaultModel": "MiniMax-M3",
        "defaultProvider": "senv-TokenApi",
        "lastChangelogVersion": "0.85.1",
        "theme": "dark",
        "powerline": {"preset": "minimal"},
        "packages": ["npm:some-local-mcp", "npm:someone-local-only"],
    }
    out = merge(existing, _vendor())
    assert out["defaultModel"] == "MiniMax-M3"
    assert out["defaultProvider"] == "senv-TokenApi"
    assert out["theme"] == "dark"
    assert out["lastChangelogVersion"] == "0.85.1"
    # 托管布尔键与 powerline 由仓库强制
    assert out["enableSkillCommands"] is True
    assert out["enableInstallTelemetry"] is False
    assert out["powerline"] == _vendor()["powerline"]
    # packages 取并集，本地独有包保留
    assert "npm:someone-local-only" in out["packages"]
    assert "npm:pi-powerline-footer" in out["packages"]
    assert "npm:some-local-mcp" in out["packages"]


def test_merge_drops_retired_package_from_existing_machine() -> None:
    existing = {
        "packages": [
            "npm:pi-mcp-adapter",
            "npm:@virdis/subagents",
            "npm:pi-agent-extensions",
            "npm:@ogulcancelik/pi-goal",
            "npm:someone-local-only",
        ],
    }
    out = merge(existing, _vendor())
    assert "npm:@virdis/subagents" not in out["packages"]
    assert "npm:pi-agent-extensions" not in out["packages"]
    # pi-goal 换代：旧包从本机剔除，由 pi-goal-x 接替
    assert "npm:@ogulcancelik/pi-goal" not in out["packages"]
    assert "npm:pi-mcp-adapter" not in out["packages"]
    assert "npm:pi-goal-x" in out["packages"]
    assert "npm:someone-local-only" in out["packages"]
    assert "npm:pi-subagents" in out["packages"]
    assert "npm:pi-powerline-footer" in out["packages"]


def test_rpiv_todo_readopted_but_pi_agent_extensions_still_retired() -> None:
    # rpiv-todo 曾因与 pi-agent-extensions 的 todos 冲突退役；后者退役后
    # 于 2026-09-27 重新收编为默认包。pi-agent-extensions 保持剔除。
    assert "npm:@juicesharp/rpiv-todo" in _vendor()["packages"]
    existing = {
        "packages": ["npm:pi-agent-extensions", "npm:@virdis/subagents"],
    }
    out = merge(existing, _vendor())
    assert "npm:pi-agent-extensions" not in out["packages"]
    assert "npm:@virdis/subagents" not in out["packages"]
    assert "npm:@juicesharp/rpiv-todo" in out["packages"]


def test_merge_uses_vendor_doc_when_no_existing() -> None:
    out = merge({}, _vendor())
    assert out["packages"] == _vendor()["packages"]
    assert out["powerline"] == _vendor()["powerline"]
    assert out["enableSkillCommands"] is True


def test_merge_is_idempotent() -> None:
    first = merge({}, _vendor())
    second = merge(first, _vendor())
    assert second == first


def test_merge_restores_builtin_mcp_after_adapter_retirement() -> None:
    # pi-mcp-adapter 会往 settings.json 写 -builtin:mcp；适配器退役后若保留
    # 该标记，本机会既没有适配器也没有内置 MCP，因此 merge 时清掉。
    existing = {
        "packages": ["npm:pi-mcp-adapter"],
        "extensions": ["-builtin:mcp", "~/.pi/agent/extensions/exit.ts"],
    }
    out = merge(existing, _vendor())
    assert "npm:pi-mcp-adapter" not in out["packages"]
    assert out["extensions"] == ["~/.pi/agent/extensions/exit.ts"]

    only_marker = merge({"extensions": ["-builtin:mcp"]}, _vendor())
    assert "extensions" not in only_marker


def test_compact_output_extension_only_replaces_renderers() -> None:
    source = (VENDOR / "extensions" / "compact-output.ts").read_text(encoding="utf-8")
    # 只换渲染，不重注册工具：重注册会连带覆盖执行逻辑和工具定义里的 cwd
    assert "registerToolRenderer" in source
    assert "registerTool(" not in source
    assert 'renderShell: "self"' in source
    assert "renderCall" in source
    assert "renderResult" in source
    assert 'registerCommand("compact-output"' in source
    assert 'let outputMode: OutputMode = "compact";' in source
    assert "const FAILURE_TAIL_LINES = 5;" in source
    assert "LEADING_CD" not in source
    assert "compactDirLabel" not in source
    for symbol in (
        "bashDescription",
        "formatBashCall",
        "Container",
        "setHiddenThinkingLabel",
        "setWorkingMessage",
        "session_start",
        "tool_execution_start",
        "tool_execution_end",
        "agent_end",
        '"quiet"',
        '"compact"',
    ):
        assert symbol in source
    for tool in ("read", "edit", "write", "bash", "grep", "find", "ls", "ffgrep", "fffind", "fff-multi-grep"):
        assert tool in source
    # 展现层不引入外部依赖
    assert "import type { ExtensionAPI }" in source
    assert '"@earendil-works/pi-tui"' in source


def test_bash_summary_extension_extends_bash_schema() -> None:
    source = (VENDOR / "extensions" / "bash-summary.ts").read_text(encoding="utf-8")
    for symbol in (
        "createBashToolDefinition",
        "Type.Object",
        "registerTool(",
        'name: "bash"',
        "description",
        "command",
        "timeout",
        "baseBash.execute",
    ):
        assert symbol in source


def test_append_system_prompt_guides_progress_and_cd() -> None:
    append_system = VENDOR / "APPEND_SYSTEM.md"
    assert append_system.is_file()
    text = append_system.read_text(encoding="utf-8").strip()
    assert text
    assert "进展" in text
    assert "cd" in text
    assert "description" in text
    assert not re.search(r"\bsk-[A-Za-z0-9]{8,}\b", text)
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)


def test_vendor_web_search_renames_tool_without_provider_or_secrets() -> None:
    text = VENDOR_WEB_SEARCH.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data == {"toolNames": {"webSearch": "web_search_access"}}
    assert "provider" not in data
    assert "model" not in data
    assert not re.search(r"\bsk-[A-Za-z0-9]{8,}\b", text)
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)


def test_pi_web_search_merge_preserves_local_fields_and_renames_web_search() -> None:
    managed = json.loads(VENDOR_WEB_SEARCH.read_text(encoding="utf-8"))
    assert pi_web_search_merge(None, managed) == {
        "toolNames": {"webSearch": "web_search_access"}
    }

    existing = {
        "toolNames": {"webSearch": "web_search_multi", "fetchContent": "fetch_page"},
        "ssrf": {"allowRanges": ["198.18.0.0/15"]},
        "proxy": "http://127.0.0.1:7890",
        "exaApiKey": "local-placeholder",
    }
    out = pi_web_search_merge(existing, managed)
    assert out["toolNames"] == {
        "webSearch": "web_search_access",
        "fetchContent": "fetch_page",
    }
    assert out["ssrf"] == {"allowRanges": ["198.18.0.0/15"]}
    assert out["proxy"] == "http://127.0.0.1:7890"
    assert out["exaApiKey"] == "local-placeholder"
    assert pi_web_search_merge(out, managed) == out


def test_pi_config_handler_deploys_web_search_without_touching_agent_dir(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"

    rc = config_handler.main(
        ["pi", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0

    assert (home / ".pi" / "agent" / "settings.json").is_file()
    assert not (home / ".pi" / "agent" / "web-search.json").exists()

    for target in (
        home / ".config" / "pi" / "web-search.json",
        home / ".pi" / "web-search.json",
    ):
        assert target.is_file()
        assert (target.stat().st_mode & 0o777) == 0o600
        assert json.loads(target.read_text(encoding="utf-8")) == {
            "toolNames": {"webSearch": "web_search_access"}
        }


def test_pi_config_handler_takeover_and_reconcile_preserve_local_web_search(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    state = home / ".local" / "state"
    xdg_target = home / ".config" / "pi" / "web-search.json"
    xdg_target.parent.mkdir(parents=True)
    xdg_target.write_text(
        json.dumps(
            {
                "toolNames": {"webSearch": "web_search_multi"},
                "ssrf": {"allowRanges": ["198.18.0.0/15"]},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("DOTF_TAKEOVER", "backup")
    rc = config_handler.main(
        [
            "pi",
            "--repo-root",
            str(ROOT),
            "--home",
            str(home),
            "--state-home",
            str(state),
            "--run-id",
            "run-takeover",
        ]
    )
    assert rc == 0
    assert json.loads(xdg_target.read_text(encoding="utf-8")) == {
        "toolNames": {"webSearch": "web_search_access"},
        "ssrf": {"allowRanges": ["198.18.0.0/15"]},
    }
    backups = list((state / "dotf" / "backups" / "run-takeover").rglob("*"))
    assert any(
        b.is_file()
        and b.name.startswith("web-search.json.")
        and "web_search_multi" in b.read_text(encoding="utf-8")
        for b in backups
    )

    # Append a local key after takeover and re-run; reconcile_owned must keep it.
    updated = json.loads(xdg_target.read_text(encoding="utf-8"))
    updated["proxy"] = "http://127.0.0.1:7890"
    xdg_target.write_text(json.dumps(updated), encoding="utf-8")

    rc = config_handler.main(
        ["pi", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0
    assert json.loads(xdg_target.read_text(encoding="utf-8")) == {
        "toolNames": {"webSearch": "web_search_access"},
        "ssrf": {"allowRanges": ["198.18.0.0/15"]},
        "proxy": "http://127.0.0.1:7890",
    }


def test_pi_audit_and_deconfig_cover_extra_configs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = home / ".local" / "state"
    (home / ".pi" / "agent").mkdir(parents=True)
    pi_mod = find_module(load_registry(ROOT / "modules.yaml"), "pi")
    assert pi_mod is not None

    before = audit_module(pi_mod, repo_root=ROOT, home=home, state_home=state)
    assert before.status == "changed"

    rc = config_handler.main(
        ["pi", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0

    after = audit_module(pi_mod, repo_root=ROOT, home=home, state_home=state)
    assert after.status == "unchanged"

    deconfig_res = deconfig_owned(
        "pi", repo_root=ROOT, home=home, state_home=state, run_id="run-deconfig"
    )
    assert deconfig_res.status == "changed"
    assert not (home / ".pi" / "agent" / "settings.json").exists()
    assert not (home / ".config" / "pi" / "web-search.json").exists()
    assert not (home / ".pi" / "web-search.json").exists()
