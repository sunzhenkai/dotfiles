"""OMP config.yml 文件级 YAML merge：展示与降噪键托管、本机偏好保留。"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

from dotf_core import config_handler  # noqa: E402
from dotf_core.config_audit import audit_module  # noqa: E402
from dotf_core.config_deploy import deconfig_owned  # noqa: E402
from dotf_core.config_producers import omp_config_merge  # noqa: E402
from dotf_core.registry import find_module, load_registry  # noqa: E402

VENDOR_CONFIG = ROOT / "agents" / "vendors" / "omp" / "config.yml"


def _vendor() -> dict:
    return yaml.safe_load(VENDOR_CONFIG.read_text(encoding="utf-8"))


def test_vendor_declares_no_provider_model_or_secret() -> None:
    vendor = _vendor()
    for key in ("modelRoles", "theme", "dev", "update", "setupVersion", "symbolPreset"):
        assert key not in vendor
    text = VENDOR_CONFIG.read_text(encoding="utf-8")
    assert not re.search(r"\bsk-[A-Za-z0-9]{8,}\b", text)
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)


def test_vendor_display_settings_are_concise() -> None:
    vendor = _vendor()
    assert vendor["display"] == {
        "toolActivity": "concise",
        "shellVisualization": False,
    }
    assert vendor["hideThinkingBlock"] is True
    assert vendor["startup"] == {
        "quiet": True,
        "changelogMode": "hidden",
    }
    assert vendor["tui"] == {
        "reactions": False,
        "renderSvg": False,
        "renderEmbeds": False,
        "autoGraph": "off",
        "showLinkUrl": False,
    }
    assert vendor["recap"] == {"enabled": False}
    assert vendor["composer"] == {"predictions": False}


def test_omp_config_merge_preserves_local_keys_and_overrides_managed() -> None:
    assert omp_config_merge(None, _vendor()) == _vendor()
    assert omp_config_merge({}, _vendor()) == _vendor()

    existing = {
        "dev": {"autoqaConsent": "granted"},
        "modelRoles": {"default": "senv-opencode/deepseek-v4.1-flash"},
        "setupVersion": 3,
        "symbolPreset": "unicode",
        "theme": {"dark": "titanium", "light": "light"},
        "update": {"auto": True},
        "display": {"toolActivity": "detailed", "showTokenUsage": True},
        "tui": {"vimMode": True, "reactions": True},
        "hideThinkingBlock": False,
    }
    out = omp_config_merge(existing, _vendor())
    assert out["dev"] == {"autoqaConsent": "granted"}
    assert out["modelRoles"] == {"default": "senv-opencode/deepseek-v4.1-flash"}
    assert out["setupVersion"] == 3
    assert out["symbolPreset"] == "unicode"
    assert out["theme"] == {"dark": "titanium", "light": "light"}
    assert out["update"] == {"auto": True}
    assert out["display"] == {
        "toolActivity": "concise",
        "shellVisualization": False,
        "showTokenUsage": True,
    }
    assert out["tui"] == {
        "vimMode": True,
        "reactions": False,
        "renderSvg": False,
        "renderEmbeds": False,
        "autoGraph": "off",
        "showLinkUrl": False,
    }
    assert out["hideThinkingBlock"] is True
    assert out["startup"] == {"quiet": True, "changelogMode": "hidden"}
    assert out["recap"] == {"enabled": False}
    assert out["composer"] == {"predictions": False}
    assert omp_config_merge(out, _vendor()) == out


def test_omp_config_handler_deploy_takeover_reconcile_and_audit(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    state = home / ".local" / "state"
    target = home / ".omp" / "agent" / "config.yml"
    omp_mod = find_module(load_registry(ROOT / "modules.yaml"), "omp")
    assert omp_mod is not None

    # 1. Pre-existing 4-space YAML from omp setup: takeover with backup preserves local keys.
    target.parent.mkdir(parents=True)
    target.write_text(
        "dev:\n"
        "    autoqaConsent: granted\n"
        "modelRoles:\n"
        "    default: senv-opencode/deepseek-v4.1-flash\n"
        "setupVersion: 3\n"
        "theme:\n"
        "    dark: titanium\n"
        "    light: light\n"
        "update:\n"
        "    auto: true\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("DOTF_TAKEOVER", "backup")
    rc = config_handler.main(
        [
            "omp",
            "--repo-root",
            str(ROOT),
            "--home",
            str(home),
            "--state-home",
            str(state),
            "--run-id",
            "run-omp-takeover",
        ]
    )
    assert rc == 0
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    deployed = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert deployed["modelRoles"] == {"default": "senv-opencode/deepseek-v4.1-flash"}
    assert deployed["theme"] == {"dark": "titanium", "light": "light"}
    assert deployed["display"]["toolActivity"] == "concise"
    assert deployed["hideThinkingBlock"] is True

    backups = list((state / "dotf" / "backups" / "run-omp-takeover").rglob("*"))
    assert any(b.is_file() and b.name.startswith("config.yml.") for b in backups)

    # 2. Re-formatting target with 4-space indentation reconciles without overwriting bytes.
    raw_four_space = yaml.safe_dump(deployed, indent=4, allow_unicode=True, sort_keys=True)
    target.write_text(raw_four_space, encoding="utf-8")
    rc = config_handler.main(
        ["omp", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0
    assert target.read_text(encoding="utf-8") == raw_four_space
    assert audit_module(omp_mod, repo_root=ROOT, home=home, state_home=state).status == "unchanged"

    # 3. Adding a new local key survives reconcile and re-run.
    deployed["symbolPreset"] = "nerd"
    target.write_text(
        yaml.safe_dump(deployed, indent=4, allow_unicode=True, sort_keys=True),
        encoding="utf-8",
    )
    rc = config_handler.main(
        ["omp", "--repo-root", str(ROOT), "--home", str(home), "--state-home", str(state)]
    )
    assert rc == 0
    after_reconcile = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert after_reconcile["symbolPreset"] == "nerd"
    assert after_reconcile["display"]["toolActivity"] == "concise"
    assert audit_module(omp_mod, repo_root=ROOT, home=home, state_home=state).status == "unchanged"

    # 4. Deconfig cleans up managed target.
    deconfig_res = deconfig_owned(
        "omp", repo_root=ROOT, home=home, state_home=state, run_id="run-omp-deconfig"
    )
    assert deconfig_res.status == "changed"
    assert not target.exists()
