"""Pure expected-content producers for registry merge/render declarations.

These callbacks may inspect only immutable source/actual bytes (plus Codex XDG
local overlay). They never write HOME, repository, or manifest state;
config_deploy retains all ownership and apply authority.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config_deploy import ConfigDeployError, ProducedContent, ProducedFile, ProducerContext
from .overlays import OverlayError, catalog_from_repo, load_overlays


def _json_object(raw: bytes | None, *, label: str) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigDeployError(f"{label} is malformed JSON") from exc
    if not isinstance(value, dict):
        raise ConfigDeployError(f"{label} must contain a JSON object")
    return value


def _copy_single(context: ProducerContext) -> ProducedContent:
    return ProducedContent(context.source_files["."])


# Antigravity's hub server rejects `~/` in skills.json ("must be an absolute
# path") despite its bundled docs claiming support, so the repo source carries
# this placeholder and the producer substitutes the deploying HOME.
_HOME_PLACEHOLDER = "@HOME@"



def _private_overlay(base: Mapping[str, Any], managed: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay public defaults without replacing machine-private plugin fields."""
    result = dict(base)
    for key, value in managed.items():
        normalized = "".join(char for char in key.lower() if char.isalnum())
        private = any(
            marker in normalized
            for marker in (
                "token",
                "secret",
                "credential",
                "account",
                "workspace",
                "path",
                "apikey",
            )
        )
        if private and key in result:
            continue
        current = result.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            result[key] = _private_overlay(current, value)
        else:
            result[key] = value
    return result

def _preserve_single(context: ProducerContext) -> ProducedContent:
    return ProducedContent(context.actual_files.get(".", context.source_files["."]))


# ---- OpenCode vendor→目标合并（原 scripts/modules/opencode/merge_config.py） ----


def _plugin_entry_identity(entry: Any) -> str:
    """Stable identity so the same plugin declared twice merges to one entry."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, Mapping):
        package = entry.get("package")
        if isinstance(package, str):
            return f"package:{package}"
    return json.dumps(entry, sort_keys=True, ensure_ascii=False)


def _plugin_entries(value: Any, *, label: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigDeployError(f"{label} plugins must be a JSON array")
    return value


def _union_plugins(vendor: Any, existing: Any) -> list[Any]:
    """Vendor entries first, then local additions; first occurrence wins."""
    merged: list[Any] = []
    seen: set[str] = set()
    for entry in _plugin_entries(vendor, label="OpenCode source") + _plugin_entries(
        existing, label="OpenCode target"
    ):
        identity = _plugin_entry_identity(entry)
        if identity in seen:
            continue
        seen.add(identity)
        merged.append(entry)
    return merged


def opencode_merge(
    existing: dict[str, Any] | None,
    vendor: dict[str, Any],
) -> dict[str, Any]:
    """Overlay vendor-managed keys into the target without clobbering local ones.

    ``plugins`` is additive: vendor and local entries union (vendor first,
    local later entries still win in the host's ordered processing) so results
    of ``opencode plugin add`` and vendor declarations coexist.
    """
    out = dict(vendor)
    if existing:
        out.update(existing)
        plugins = _union_plugins(vendor.get("plugins"), existing.get("plugins"))
        if plugins:
            out["plugins"] = plugins
        else:
            out.pop("plugins", None)
    return out


def _opencode_factory(repo_root: Path):
    def produce(context: ProducerContext) -> list[ProducedFile]:
        outputs: list[ProducedFile] = []
        source_doc: dict[str, Any] | None = None
        for path, content in sorted(context.source_files.items()):
            if path.startswith("agents/") and path.endswith(".md"):
                outputs.append(ProducedFile(path, content))
            elif path.startswith("bin/") and path.endswith(".sh"):
                outputs.append(ProducedFile(path, content))
            elif path == "opencode.json":
                source_doc = _json_object(content, label="OpenCode source")
        if source_doc is None:
            raise ConfigDeployError("OpenCode source is missing opencode.json")

        actual_raw = context.actual_files.get("opencode.json")
        actual_doc = _json_object(actual_raw, label="OpenCode target")
        outputs.append(
            ProducedFile(
                "opencode.json",
                opencode_merge(actual_doc or None, source_doc),
                format="json",
                reconcile_owned=actual_raw is not None,
            )
        )
        return outputs

    return produce


def _logseq(context: ProducerContext) -> list[ProducedFile]:
    outputs: list[ProducedFile] = []
    for path, source in sorted(context.source_files.items()):
        if path == ".gitignore":
            continue
        if path.endswith(".json"):
            managed = _json_object(source, label=f"Logseq source {path}")
            actual = _json_object(context.actual_files.get(path), label=f"Logseq target {path}")
            outputs.append(
                ProducedFile(
                    path,
                    _private_overlay(actual, managed),
                    format="json",
                    reconcile_owned=True,
                )
            )
        else:
            outputs.append(ProducedFile(path, source))
    return outputs


# ---- Codex base + XDG overlay 合并（原 scripts/modules/codex/merge_config.py） ----

_CODEX_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_CODEX_LOCAL_MARKER = (
    "\n# ============================================================\n"
    "# ↓↓↓ 以下来自 XDG dotf overlay（机器特定，不纳入 git） ↓↓↓\n"
)
_CODEX_PROJECT_HEADER_RE = re.compile(r"^\[projects(?:\.[^\]]*)?\]\s*$")


def codex_expand_env(text: str, environ: dict[str, str] | None = None) -> str:
    """Replace ${VAR} from the environment; leave unknown placeholders intact."""
    env = os.environ if environ is None else environ

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        value = env.get(key)
        return value if value else match.group(0)

    return _CODEX_PLACEHOLDER_RE.sub(repl, text)


def _codex_project_keys(text: str) -> set[str]:
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return set()
    projects = document.get("projects")
    if not isinstance(projects, dict):
        return set()
    return {str(key) for key in projects}


def _codex_extract_project_tables(text: str) -> list[str]:
    """Return raw ``[projects...]`` tables, omitting trailing comment footnotes."""
    lines = text.splitlines(keepends=True)
    blocks: list[str] = []
    index = 0
    while index < len(lines):
        if not _CODEX_PROJECT_HEADER_RE.match(lines[index].rstrip("\n")):
            index += 1
            continue
        start = index
        index += 1
        while index < len(lines) and not lines[index].lstrip().startswith("["):
            index += 1
        block_lines = lines[start:index]
        while block_lines and block_lines[-1].lstrip().startswith("#"):
            block_lines.pop()
        while block_lines and not block_lines[-1].strip():
            block_lines.pop()
        if block_lines:
            blocks.append("".join(block_lines).rstrip() + "\n")
    return blocks


def _codex_harvest_runtime_projects(managed: str, actual: str | None) -> str:
    """Keep Codex-written ``[projects]`` that are not already in managed output."""
    if not actual or not actual.strip():
        return managed
    existing = _codex_project_keys(managed)
    extras: list[str] = []
    for block in _codex_extract_project_tables(actual):
        keys = _codex_project_keys(block)
        if not keys or keys <= existing:
            continue
        extras.append(block if block.endswith("\n") else f"{block}\n")
        existing |= keys
    if not extras:
        return managed
    text = managed if managed.endswith("\n") else f"{managed}\n"
    if not text.endswith("\n\n"):
        text += "\n"
    return text + "".join(extras)


def codex_merge(
    base: str,
    local: str | None = None,
    actual: str | None = None,
) -> str:
    text = base
    if local and local.strip():
        if not text.endswith("\n"):
            text += "\n"
        text += _CODEX_LOCAL_MARKER + local
        if not text.endswith("\n"):
            text += "\n"
    return codex_expand_env(_codex_harvest_runtime_projects(text, actual))


def _codex_factory(repo_root: Path, home: Path):
    def _toml_document(raw: bytes, *, label: str) -> tuple[str, dict[str, Any]]:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigDeployError(f"{label} is not UTF-8") from exc
        try:
            import tomllib

            document = tomllib.loads(text)
        except (ImportError, ValueError) as exc:
            raise ConfigDeployError(f"{label} is malformed TOML") from exc
        return text, document

    def produce(context: ProducerContext) -> list[ProducedFile]:
        base_raw = context.source_files.get("config.toml")
        if base_raw is None:
            raise ConfigDeployError("Codex source is missing config.toml")
        base, _ = _toml_document(base_raw, label="Codex base")

        try:
            local = load_overlays(
                repo_root=repo_root,
                catalog=catalog_from_repo(repo_root),
                home=home,
            ).codex_local_toml
        except OverlayError as exc:
            raise ConfigDeployError(f"Codex external overlay is invalid: {exc}") from exc

        actual_raw = context.actual_files.get("config.toml")
        actual_text: str | None = None
        if actual_raw is not None:
            actual_text, _ = _toml_document(actual_raw, label="Codex target")

        return [
            ProducedFile(
                "config.toml",
                codex_merge(base, local, actual=actual_text),
                format="toml",
                reconcile_owned=actual_raw is not None,
            )
        ]

    return produce


# Pi packages retired from the dotf-managed defaults: they are removed from
# ``packages`` even when a machine installed them previously, so replacing a
# default with a successor is declarative rather than a one-off cleanup.
# (@juicesharp/rpiv-todo was retired 2026-07 for conflicting with the then
# installed pi-agent-extensions' ``todos``; re-adopted as a default on
# 2026-09-27 after pi-agent-extensions itself was retired.)
_PI_RETIRED_PACKAGES = frozenset({
    "npm:@virdis/subagents",
    # Bundled a hard-coded powerline footer that replaced Pi's native footer
    # and dropped token / cache-hit metrics. Succeeded by pi-powerline-footer.
    "npm:pi-agent-extensions",
    # Succeeded by pi-goal-x (independent completion auditor).
    "npm:@ogulcancelik/pi-goal",
    # Replaced by Pi's built-in ``mcp`` extension: the adapter took over
    # ``/mcp``, and switching back keeps ``mcp.json`` the single source.
    "npm:pi-mcp-adapter",
})

# The adapter turned Pi's built-in MCP off by writing ``-builtin:mcp`` here.
# Keeping that marker after the adapter is gone would leave the machine with
# no MCP at all, so the disable marker is dropped.
_PI_BUILTIN_MCP_DISABLE = "-builtin:mcp"


def pi_settings_merge(
    existing: Mapping[str, Any] | None,
    managed: Mapping[str, Any],
) -> dict[str, Any]:
    """Overlay dotf-managed Pi settings without clobbering local preferences.

    Managed booleans (telemetry etc.) and ``powerline`` are authoritative;
    ``packages`` is a union so the defaults declared in the repo and locally
    installed Pi extensions both survive, minus any retired package. Every
    other local key (``defaultModel``, ``theme``, ``lastChangelogVersion``,
    provider auth) is preserved.
    """
    result = dict(existing or {})
    for key, value in managed.items():
        if key == "packages":
            merged: list[Any] = []
            for entry in list(result.get("packages") or []) + list(value or []):
                if entry and entry not in _PI_RETIRED_PACKAGES and entry not in merged:
                    merged.append(entry)
            result["packages"] = merged
        else:
            result[key] = value

    extensions = result.get("extensions")
    if isinstance(extensions, list):
        kept = [
            entry
            for entry in extensions
            if not (isinstance(entry, str) and entry.strip() == _PI_BUILTIN_MCP_DISABLE)
        ]
        if kept:
            result["extensions"] = kept
        else:
            del result["extensions"]
    return result


def _pi_factory(repo_root: Path):
    def produce(context: ProducerContext) -> list[ProducedFile]:
        outputs: list[ProducedFile] = []
        for path, source in sorted(context.source_files.items()):
            if path == "settings.json":
                managed = _json_object(source, label="Pi source settings.json")
                actual_raw = context.actual_files.get(path)
                actual = _json_object(actual_raw, label="Pi target settings.json")
                outputs.append(
                    ProducedFile(
                        path,
                        pi_settings_merge(actual, managed),
                        format="json",
                        reconcile_owned=actual_raw is not None,
                    )
                )
            else:
                outputs.append(ProducedFile(path, source))
        return outputs

    return produce


def pi_web_search_merge(
    existing: Mapping[str, Any] | None,
    managed: Mapping[str, Any],
) -> dict[str, Any]:
    """Overlay dotf-managed Pi web-search.json keys while preserving local config."""
    result = dict(existing or {})
    for key, value in managed.items():
        if key == "toolNames" and isinstance(value, Mapping):
            existing_names = result.get("toolNames")
            merged_names = dict(existing_names) if isinstance(existing_names, Mapping) else {}
            for name_key, name_value in value.items():
                merged_names[name_key] = name_value
            result["toolNames"] = merged_names
        else:
            result[key] = value
    return result


def _pi_web_search_factory():
    def produce(context: ProducerContext) -> ProducedContent:
        managed = _json_object(context.source_files["."], label="Pi source web-search.json")
        actual_raw = context.actual_files.get(".")
        actual = _json_object(actual_raw, label="Pi target web-search.json")
        return ProducedContent(
            pi_web_search_merge(actual, managed),
            format="json",
            reconcile_owned=actual_raw is not None,
        )

    return produce


def _antigravity_factory(home: Path):
    """Expand the `@HOME@` placeholder Antigravity's skills.json requires absolute.

    The hub server (2.34.0) rejects `~/.agents/skills` with "must be an absolute
    path" even though its bundled docs claim `~/` support, so the bridge has to
    carry the concrete path. HOME must not be committed, hence the placeholder.
    """

    def produce(context: ProducerContext) -> ProducedContent:
        source = context.source_files["."]
        try:
            text = source.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigDeployError("Antigravity skills.json is not UTF-8") from exc
        expanded = text.replace(_HOME_PLACEHOLDER, str(home))
        if _HOME_PLACEHOLDER in expanded:
            raise ConfigDeployError("Antigravity skills.json left an @HOME@ placeholder")
        return ProducedContent(expanded.encode("utf-8"), format="json")

    return produce


def producer_for(
    module_name: str,
    *,
    repo_root: os.PathLike[str] | str,
    home: os.PathLike[str] | str,
    config_id: str | None = None,
):
    """Return the reviewed pure producer for one merge/render declaration."""
    repo = Path(repo_root).absolute()
    home_path = Path(home).absolute()
    if config_id is not None:
        if module_name == "pi" and config_id in {"web-search-xdg", "web-search-legacy"}:
            return _pi_web_search_factory()
        raise ConfigDeployError(
            f"strategy module {module_name} extra config {config_id!r} has no reviewed pure producer"
        )
    factories = {
        "agents": _copy_single,
        "kimi-code": _preserve_single,
        "logseq": _logseq,
    }
    if module_name == "antigravity":
        return _antigravity_factory(home_path)
    if module_name == "codex":
        return _codex_factory(repo, home_path)
    if module_name == "opencode":
        return _opencode_factory(repo)
    if module_name == "pi":
        return _pi_factory(repo)
    try:
        return factories[module_name]
    except KeyError as exc:
        raise ConfigDeployError(
            f"strategy module {module_name} has no reviewed pure producer"
        ) from exc
