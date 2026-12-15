"""Grok config.toml 文件级 TOML merge：托管 [ui].permission_mode 与 [compat.cursor].rules，保留本机偏好。"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from dotf_core import config_handler  # noqa: E402
from dotf_core.config_audit import audit_module  # noqa: E402
from dotf_core.config_deploy import deconfig_owned  # noqa: E402
from dotf_core.config_producers import grok_config_merge  # noqa: E402
from dotf_core.registry import find_module, load_registry  # noqa: E402

VENDOR_CONFIG = ROOT / "agents" / "vendors" / "grok" / "config.toml"


def _vendor_text() -> str:
    return VENDOR_CONFIG.read_text(encoding="utf-8")


def test_vendor_declares_no_model_or_secret() -> None:
    text = _vendor_text()
    doc = tomllib.loads(text)
    assert doc["ui"]["permission_mode"] == "auto"
    assert doc["compat"]["cursor"]["rules"] is False
    assert doc["compat"]["cursor"]["hooks"] is False
    assert "models" not in doc
    assert not re.search(r"\b(?:sk|xai)-[A-Za-z0-9_-]{8,}\b", text)
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)


def test_grok_config_merge_preserves_local_keys_and_overrides_managed() -> None:
    vendor = _vendor_text()
    assert grok_config_merge(vendor, None) == vendor
    assert grok_config_merge(vendor, "   \n") == vendor

    existing = (
        'custom_top = "keep"\n\n'
        "[models]\n"
        'default = "grok-4.6"\n\n'
        "[ui]\n"
        'permission_mode = "default"\n'
        "show_thinking_blocks = false\n\n"
        "[compat.cursor]\n"
        "rules = true\n"
        "hooks = true\n"
        "skills = false\n\n"
        "[compat.claude]\n"
        "skills = true\n\n"
        "[[hooks]]\n"
        'event = "stop"\n'
    )
    merged = grok_config_merge(vendor, existing)
    doc = tomllib.loads(merged)
    assert doc["custom_top"] == "keep"
    assert doc["models"] == {"default": "grok-4.6"}
    assert doc["ui"] == {"permission_mode": "auto", "show_thinking_blocks": False}
    assert doc["compat"]["cursor"] == {"rules": False, "hooks": False, "skills": False}
    assert doc["compat"]["claude"] == {"skills": True}
    assert doc["hooks"] == [{"event": "stop"}]
    # 幂等
    assert grok_config_merge(vendor, merged) == merged


def test_grok_config_handler_deploy_takeover_reconcile_and_audit(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = home / ".local" / "state"
    target = home / ".grok" / "config.toml"
    grok_mod = find_module(load_registry(ROOT / "modules.yaml"), "grok")
    assert grok_mod is not None

    # 1. Pre-existing ~/.grok/config.toml: takeover with backup preserves [models].
    target.parent.mkdir(parents=True)
    target.write_text(
        '[models]\ndefault = "default"\n\n[ui]\npermission_mode = "default"\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("DOTF_TAKEOVER", "backup")
    rc = config_handler.main(
        [
            "grok",
            "--repo-root",
            str(ROOT),
            "--home",
            str(home),
            "--state-home",
            str(state),
            "--run-id",
            "run-grok-takeover",
        ]
    )
    assert rc == 0
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    deployed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert deployed["models"] == {"default": "default"}
    assert deployed["ui"]["permission_mode"] == "auto"
    assert deployed["compat"]["cursor"]["rules"] is False
    assert deployed["compat"]["cursor"]["hooks"] is False

    backups = list((state / "dotf" / "backups" / "run-grok-takeover").rglob("*"))
    assert any(b.is_file() and b.name.startswith("config.toml.") for b in backups)
    assert audit_module(grok_mod, repo_root=ROOT, home=home, state_home=state).status == "unchanged"

    # 2. Unmanaged local [models] edit survives reconcile without clobbering bytes.
    edited = target.read_text(encoding="utf-8").replace('default = "default"', 'default = "grok-4.6"')
    target.write_text(edited, encoding="utf-8")
    rc = config_handler.main(
        ["grok", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0
    assert target.read_text(encoding="utf-8") == edited
    assert audit_module(grok_mod, repo_root=ROOT, home=home, state_home=state).status == "unchanged"

    # 3. Flipping managed [compat.cursor].rules to true triggers drift and reconciles back.
    target.write_text(
        target.read_text(encoding="utf-8").replace("rules = false", "rules = true"),
        encoding="utf-8",
    )
    assert audit_module(grok_mod, repo_root=ROOT, home=home, state_home=state).status == "changed"
    rc = config_handler.main(
        ["grok", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0
    reconciled = tomllib.loads(target.read_text(encoding="utf-8"))
    assert reconciled["models"] == {"default": "grok-4.6"}
    assert reconciled["compat"]["cursor"]["rules"] is False
    assert audit_module(grok_mod, repo_root=ROOT, home=home, state_home=state).status == "unchanged"

    # 4. Deconfig cleans up managed target.
    deconfig_res = deconfig_owned(
        "grok", repo_root=ROOT, home=home, state_home=state, run_id="run-grok-deconfig"
    )
    assert deconfig_res.status == "changed"
    assert not target.exists()
