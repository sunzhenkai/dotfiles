"""Read-only inventory for the TUI. Never writes HOME or the repository."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from dotf_core import registry as modules  # noqa: E402


MODULE_ACTIONS = ("install", "config", "doctor", "uninstall", "deconfig")


@dataclass(frozen=True, slots=True)
class Selectable:
    label: str
    action: str
    selector: str
    zone: str
    status: str = ""


def _module_actions(mod: dict) -> tuple[str, ...]:
    out: list[str] = []
    if modules.has_install(mod):
        out.append("install")
    if modules.has_config(mod):
        out.extend(("config", "deconfig"))
    if modules.has_doctor(mod):
        out.append("doctor")
    if modules.has_uninstall(mod):
        out.append("uninstall")
    return tuple(out)


def list_module_selectables(os_id: str | None = None) -> list[Selectable]:
    resolved = os_id or modules.detect_os()
    items: list[Selectable] = []
    for mod in modules.filter_modules(modules.load_registry(), os_id=resolved):
        name = str(mod["name"])
        for action in _module_actions(mod):
            items.append(
                Selectable(
                    label=f"{name} / {action}",
                    action=action,
                    selector=name,
                    zone="modules",
                    status="ready",
                )
            )
    return items


def all_selectables(root: Path, *, os_id: str | None = None, home: Path | None = None) -> list[Selectable]:
    del root, home
    return list_module_selectables(os_id)
