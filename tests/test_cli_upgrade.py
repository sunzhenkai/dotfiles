"""CLI contract tests for dotf outdated and dotf upgrade."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import run_dotf
from dotf_cli.__main__ import main as cli_main
from dotf_core import packages


def test_outdated_and_upgrade_help(tmp_home: Path) -> None:
    res_out = run_dotf("outdated", "-h")
    assert res_out.returncode == 0
    assert "dotf outdated" in res_out.stdout

    res_up = run_dotf("upgrade", "-h")
    assert res_up.returncode == 0
    assert "dotf upgrade" in res_up.stdout


def test_outdated_offline_json_in_isolated_home(tmp_home: Path) -> None:
    res = run_dotf("outdated", "--offline", "--json")
    assert res.returncode == 0
    doc = json.loads(res.stdout)
    assert doc["ok"] is True
    assert doc["command"] == "outdated"
    data = doc["data"]
    assert "os_id" in data
    assert "backends" in data
    assert "items" in data
    assert "excluded" in data
    assert "summary" in data


def test_upgrade_check_and_dry_run_offline_without_yes(tmp_home: Path) -> None:
    res_check = run_dotf("upgrade", "--check", "--offline", "--json")
    assert res_check.returncode == 0
    doc_check = json.loads(res_check.stdout)
    assert doc_check["ok"] is True
    assert doc_check["command"] == "upgrade"
    assert doc_check["data"]["check_only"] is True

    res_dry = run_dotf("upgrade", "--dry-run", "--offline", "--json")
    assert res_dry.returncode == 0
    doc_dry = json.loads(res_dry.stdout)
    assert doc_dry["ok"] is True
    assert doc_dry["command"] == "upgrade"


@pytest.mark.parametrize("target", ["sdk", "mise", "python@3.13"])
def test_upgrade_rejects_excluded_sdk_targets(tmp_home: Path, target: str) -> None:
    res = run_dotf("upgrade", target)
    assert res.returncode == 1
    assert "[dotf] usage:" in res.stderr
    assert "排除" in res.stderr


def test_independent_command_guards(tmp_home: Path) -> None:
    res1 = run_dotf("nvim", "upgrade")
    assert res1.returncode == 1
    assert "[dotf] usage:" in res1.stderr

    res2 = run_dotf("-i", "outdated")
    assert res2.returncode == 1
    assert "[dotf] usage:" in res2.stderr


def test_upgrade_non_tty_without_yes_fails_env(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_report = packages.CheckReport(
        os_id="linux",
        backends=[packages.BackendInfo("standalone", True)],
        items=[
            packages.PackageItem(
                name="senv",
                backend="standalone",
                current="0.1.79",
                latest="0.1.80",
                status="outdated",
                upgradable=True,
                module="senv",
            )
        ],
    )
    monkeypatch.setattr(packages, "check_packages", lambda **kwargs: fake_report)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)

    rc = cli_main(["upgrade"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "[dotf] env:" in err
    assert "--yes" in err


def test_existing_help_and_update_untouched(tmp_home: Path) -> None:
    res = run_dotf("-h")
    assert res.returncode == 0
    assert "outdated" in res.stdout
    assert "upgrade" in res.stdout
    assert "模块动作没有 update" in res.stdout


def test_outdated_renders_unknown_current_and_path_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_report = packages.CheckReport(
        os_id="darwin",
        backends=[packages.BackendInfo("standalone", True)],
        items=[
            packages.PackageItem(
                name="mdserve",
                backend="standalone",
                current=None,
                latest="0.2.0",
                status="unknown",
                upgradable=False,
                module="mdserve",
                path="/Users/user/.local/bin/mdserve",
                reason="current version unreadable",
            )
        ],
    )
    monkeypatch.setattr(packages, "check_packages", lambda **kwargs: fake_report)

    rc = cli_main(["outdated"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "mdserve" in out
    assert "unknown" in out
    assert "未知 1 项" in out
    assert "/Users/user/.local/bin/mdserve" in out
