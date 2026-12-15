"""Pure expected-content producers for registry merge/render declarations.

These callbacks may inspect only immutable source/actual bytes (plus Codex XDG
local overlay). They never write HOME, repository, or manifest state;
config_deploy retains all ownership and apply authority.
"""

from __future__ import annotations

import copy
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
        merged = opencode_merge(actual_doc or None, source_doc)
        # Preserve original bytes/key order when semantically equal so CLI key
        # reordering (e.g. `opencode mcp add`) does not trigger false drift.
        content: bytes | dict[str, Any] = (
            actual_raw if actual_raw is not None and merged == actual_doc else merged
        )
        outputs.append(
            ProducedFile(
                "opencode.json",
                content,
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


_CODEX_TABLE_HEADER_RE = re.compile(r"^\s*\[(?:\[)?\s*([^\]]+?)\s*\](?:\])?\s*(?:#.*)?$")


def _toml_subset_matches(managed: Mapping[str, Any], actual: Mapping[str, Any]) -> bool:
    """Return True when every key/value in ``managed`` is present and equal in ``actual``."""
    for key, expected in managed.items():
        if key not in actual:
            return False
        current = actual[key]
        if isinstance(expected, Mapping):
            if not isinstance(current, Mapping) or not _toml_subset_matches(expected, current):
                return False
        elif current != expected:
            return False
    return True


def _strip_toml_comment(line: str) -> str:
    """Strip an unquoted trailing TOML comment from a single line."""
    in_dq = False
    in_sq = False
    escaped = False
    for idx, ch in enumerate(line):
        if in_dq:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_dq = False
        elif in_sq:
            if ch == "'":
                in_sq = False
        else:
            if ch == '"':
                in_dq = True
            elif ch == "'":
                in_sq = True
            elif ch == "#":
                return line[:idx]
    return line


def _toml_bracket_delta(line: str, state: dict[str, Any]) -> int:
    """Update multiline string state and return net bracket/brace delta outside strings."""
    delta = 0
    i = 0
    n = len(line)
    while i < n:
        ml = state["ml"]
        if ml is not None:
            if line.startswith(ml, i):
                state["ml"] = None
                i += 3
                continue
            if ml == '"""' and line[i] == "\\":
                i += 2
                continue
            i += 1
            continue
        ch = line[i]
        if state["sq"]:
            if ch == "'":
                state["sq"] = False
            i += 1
            continue
        if state["dq"]:
            if state["esc"]:
                state["esc"] = False
            elif ch == "\\":
                state["esc"] = True
            elif ch == '"':
                state["dq"] = False
            i += 1
            continue
        if line.startswith('"""', i):
            state["ml"] = '"""'
            i += 3
            continue
        if line.startswith("'''", i):
            state["ml"] = "'''"
            i += 3
            continue
        if ch == '"':
            state["dq"] = True
        elif ch == "'":
            state["sq"] = True
        elif ch == "#":
            break
        elif ch in "[{":
            delta += 1
        elif ch in "]}":
            delta -= 1
        i += 1
    return delta


def _split_toml_sections(text: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """Split TOML text into top-level lines and ``(header_line, body_lines)`` sections."""
    lines = text.splitlines(keepends=True)
    top_lines: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    cur_header: str | None = None
    cur_body: list[str] = []
    depth = 0
    state: dict[str, Any] = {"ml": None, "dq": False, "sq": False, "esc": False}

    for line in lines:
        in_top_context = depth == 0 and state["ml"] is None and not state["dq"] and not state["sq"]
        if in_top_context and _CODEX_TABLE_HEADER_RE.match(line.rstrip("\r\n")):
            if cur_header is not None:
                sections.append((cur_header, cur_body))
            cur_header = line
            cur_body = []
            continue
        if cur_header is None:
            top_lines.append(line)
        else:
            cur_body.append(line)
        depth = max(0, depth + _toml_bracket_delta(line, state))

    if cur_header is not None:
        sections.append((cur_header, cur_body))
    return top_lines, sections


def _extract_toml_statements(lines: list[str]) -> list[tuple[str, str]]:
    """Extract ``(key, raw_statement)`` pairs from a list of TOML body/top lines."""
    stmts: list[tuple[str, str]] = []
    buf: list[str] = []
    depth = 0
    state: dict[str, Any] = {"ml": None, "dq": False, "sq": False, "esc": False}

    for line in lines:
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        buf.append(line)
        depth = max(0, depth + _toml_bracket_delta(line, state))
        if depth == 0 and state["ml"] is None and not state["dq"] and not state["sq"]:
            raw_stmt = "".join(buf)
            try:
                parsed = tomllib.loads(raw_stmt)
            except tomllib.TOMLDecodeError:
                parsed = {}
            if len(parsed) == 1:
                key = next(iter(parsed))
                stmts.append((key, raw_stmt if raw_stmt.endswith("\n") else f"{raw_stmt}\n"))
            buf = []
    return stmts


def _trim_trailing_trivia(lines: list[str]) -> list[str]:
    trimmed = list(lines)
    while trimmed and trimmed[-1].lstrip().startswith("#"):
        trimmed.pop()
    while trimmed and not trimmed[-1].strip():
        trimmed.pop()
    return trimmed


def _codex_harvest_unmanaged(managed: str, actual: str) -> str:
    """Preserve unmanaged top-level keys, extra table keys, and unmanaged tables."""
    managed_doc = tomllib.loads(managed)
    actual_top, actual_sections = _split_toml_sections(actual)

    # 1. Unmanaged top-level keys -> insert before first table in managed
    extra_top: list[str] = []
    for key, raw_stmt in _extract_toml_statements(actual_top):
        if key not in managed_doc:
            extra_top.append(raw_stmt)

    # 2. Extra keys in managed single-level tables (excluding projects) & unmanaged tables
    extra_table_stmts: dict[str, list[str]] = {}
    extra_blocks: list[str] = []
    managed_projects = set(
        str(k) for k in (managed_doc.get("projects") or {}) if isinstance(managed_doc.get("projects"), dict)
    )

    for header, body in actual_sections:
        clean_body = _trim_trailing_trivia(body)
        block = header + "".join(clean_body)
        if not block.endswith("\n"):
            block += "\n"
        try:
            parsed = tomllib.loads(block)
        except tomllib.TOMLDecodeError:
            continue
        if not parsed:
            continue

        top_key = next(iter(parsed))
        if top_key == "projects":
            proj_keys = _codex_project_keys(block)
            if not proj_keys or proj_keys <= managed_projects:
                continue
            extra_blocks.append(block)
            managed_projects |= proj_keys
            continue

        if top_key not in managed_doc:
            extra_blocks.append(block)
            continue

        # top_key is in managed_doc: check if it's a single-level table or a subtable
        top_val = parsed[top_key]
        managed_val = managed_doc[top_key]
        if not isinstance(top_val, dict) or not isinstance(managed_val, dict):
            continue

        # Detect subtable like [root.sub] by checking header dot depth outside quotes
        header_inner = _strip_toml_comment(header).strip().strip("[]").strip()
        is_subtable = "." in header_inner and not (
            header_inner.startswith(('"', "'")) and header_inner.endswith(('"', "'"))
        )
        if is_subtable:
            sub_keys = set(top_val.keys())
            if not (sub_keys <= set(managed_val.keys())):
                extra_blocks.append(block)
        else:
            missing_stmts = [
                raw_stmt
                for k, raw_stmt in _extract_toml_statements(clean_body)
                if k not in managed_val
            ]
            if missing_stmts:
                extra_table_stmts.setdefault(top_key, []).extend(missing_stmts)

    # Assemble managed text with extra_top and extra_table_stmts
    m_top, m_sections = _split_toml_sections(managed)
    out_parts: list[str] = []
    if extra_top:
        top_text = "".join(m_top).rstrip("\n")
        if top_text:
            out_parts.append(top_text + "\n")
        out_parts.append("".join(extra_top))
        if m_sections:
            out_parts.append("\n")
    else:
        out_parts.append("".join(m_top))

    for idx, (header, body) in enumerate(m_sections):
        sec_text = header + "".join(body)
        try:
            sec_parsed = tomllib.loads(sec_text)
        except tomllib.TOMLDecodeError:
            sec_parsed = {}
        sec_key = next(iter(sec_parsed)) if sec_parsed else None
        if sec_key and sec_key in extra_table_stmts:
            # Insert before trailing blank lines of this section
            body_trimmed = list(body)
            trailing_blanks: list[str] = []
            while body_trimmed and not body_trimmed[-1].strip():
                trailing_blanks.insert(0, body_trimmed.pop())
            sec_text = header + "".join(body_trimmed)
            if not sec_text.endswith("\n"):
                sec_text += "\n"
            sec_text += "".join(extra_table_stmts[sec_key]) + "".join(trailing_blanks)
            if idx + 1 < len(m_sections) and not trailing_blanks:
                sec_text += "\n"
        out_parts.append(sec_text)

    assembled = "".join(out_parts)
    if extra_blocks:
        if assembled and not assembled.endswith("\n"):
            assembled += "\n"
        if assembled and not assembled.endswith("\n\n"):
            assembled += "\n"
        assembled += "\n".join(b.rstrip("\n") for b in extra_blocks) + "\n"

    tomllib.loads(assembled)
    return assembled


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
    managed_text = codex_expand_env(text)
    if not actual or not actual.strip():
        return managed_text
    try:
        managed_doc = tomllib.loads(managed_text)
        actual_doc = tomllib.loads(actual)
    except tomllib.TOMLDecodeError:
        return codex_expand_env(_codex_harvest_runtime_projects(text, actual))
    if _toml_subset_matches(managed_doc, actual_doc):
        return actual
    return _codex_harvest_unmanaged(managed_text, actual)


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


def _omp_yaml_object(raw: bytes | None, *, label: str) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - project bootstrap requires PyYAML
        raise ConfigDeployError("YAML producer requires PyYAML") from exc
    try:
        text = raw.decode("utf-8")
        value = yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigDeployError(f"{label} is malformed YAML") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigDeployError(f"{label} must contain a YAML mapping")
    return value


def omp_config_merge(
    existing: Mapping[str, Any] | None,
    managed: Mapping[str, Any],
) -> dict[str, Any]:
    """Recursively overlay dotf-managed OMP config keys without clobbering local ones."""
    result = copy.deepcopy(dict(existing or {}))
    for key, value in managed.items():
        current = result.get(key)
        if isinstance(value, Mapping) and isinstance(current, Mapping):
            result[key] = omp_config_merge(current, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _toml_table_path(header: str) -> tuple[str, ...] | None:
    try:
        parsed = tomllib.loads(header.strip() + "\n")
    except tomllib.TOMLDecodeError:
        return None
    parts: list[str] = []
    node: Any = parsed
    while isinstance(node, dict) and len(node) == 1:
        key, nxt = next(iter(node.items()))
        parts.append(key)
        node = nxt
    if isinstance(node, dict) and not node and parts:
        return tuple(parts)
    return None


def _lookup_toml_table(doc: Mapping[str, Any], path: tuple[str, ...]) -> Mapping[str, Any] | None:
    node: Any = doc
    for part in path:
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, Mapping) else None


def grok_config_merge(managed: str, actual: str | None = None) -> str:
    """Merge dotf-managed Grok config.toml keys while preserving unmanaged local tables and keys."""
    if not actual or not actual.strip():
        return managed
    managed_doc = tomllib.loads(managed)
    actual_doc = tomllib.loads(actual)
    if _toml_subset_matches(managed_doc, actual_doc):
        return actual

    m_top, m_sections = _split_toml_sections(managed)
    managed_section_paths = {
        path for header, _ in m_sections if (path := _toml_table_path(header)) is not None
    }

    actual_top, actual_sections = _split_toml_sections(actual)
    extra_top: list[str] = [
        raw_stmt
        for key, raw_stmt in _extract_toml_statements(actual_top)
        if key not in managed_doc
    ]

    extra_table_stmts: dict[tuple[str, ...], list[str]] = {}
    extra_blocks: list[str] = []
    for header, body in actual_sections:
        clean_body = _trim_trailing_trivia(body)
        block = header + "".join(clean_body)
        if not block.endswith("\n"):
            block += "\n"
        try:
            parsed = tomllib.loads(block)
        except tomllib.TOMLDecodeError:
            continue
        if not parsed:
            continue

        path = _toml_table_path(header)
        managed_table = _lookup_toml_table(managed_doc, path) if path else None
        if managed_table is None:
            extra_blocks.append(block)
            continue

        missing_stmts = [
            raw_stmt
            for k, raw_stmt in _extract_toml_statements(clean_body)
            if k not in managed_table
        ]
        if missing_stmts:
            if path in managed_section_paths:
                extra_table_stmts.setdefault(path, []).extend(missing_stmts)
            else:
                extra_blocks.append(header + "".join(missing_stmts))

    out_parts: list[str] = []
    if extra_top:
        top_text = "".join(m_top).rstrip("\n")
        if top_text:
            out_parts.append(top_text + "\n")
        out_parts.append("".join(extra_top))
        if m_sections:
            out_parts.append("\n")
    else:
        out_parts.append("".join(m_top))

    for idx, (header, body) in enumerate(m_sections):
        sec_path = _toml_table_path(header)
        sec_text = header + "".join(body)
        if sec_path and sec_path in extra_table_stmts:
            body_trimmed = list(body)
            trailing_blanks: list[str] = []
            while body_trimmed and not body_trimmed[-1].strip():
                trailing_blanks.insert(0, body_trimmed.pop())
            sec_text = header + "".join(body_trimmed)
            if not sec_text.endswith("\n"):
                sec_text += "\n"
            sec_text += "".join(extra_table_stmts[sec_path]) + "".join(trailing_blanks)
            if idx + 1 < len(m_sections) and not trailing_blanks:
                sec_text += "\n"
        out_parts.append(sec_text)

    assembled = "".join(out_parts)
    if extra_blocks:
        if assembled and not assembled.endswith("\n"):
            assembled += "\n"
        if assembled and not assembled.endswith("\n\n"):
            assembled += "\n"
        assembled += "\n".join(b.rstrip("\n") for b in extra_blocks) + "\n"

    tomllib.loads(assembled)
    return assembled


def _grok_factory():
    def _decode_toml(raw: bytes, *, label: str) -> str:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ConfigDeployError(f"{label} is not UTF-8") from exc
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigDeployError(f"{label} is malformed TOML") from exc
        return text

    def produce(context: ProducerContext) -> ProducedContent:
        managed_text = _decode_toml(context.source_files["."], label="Grok source config.toml")
        actual_raw = context.actual_files.get(".")
        actual_text = (
            _decode_toml(actual_raw, label="Grok target config.toml")
            if actual_raw is not None
            else None
        )
        return ProducedContent(
            grok_config_merge(managed_text, actual_text),
            format="toml",
            reconcile_owned=actual_raw is not None,
        )

    return produce


def _omp_factory():
    def produce(context: ProducerContext) -> ProducedContent:
        managed = _omp_yaml_object(context.source_files["."], label="OMP source config.yml")
        actual_raw = context.actual_files.get(".")
        actual = _omp_yaml_object(actual_raw, label="OMP target config.yml")
        merged = omp_config_merge(actual or None, managed)
        # Preserve original bytes when semantically equal so omp's 4-space YAML
        # formatting does not trigger false drift against PyYAML's 2-space dump.
        content: bytes | dict[str, Any] = (
            actual_raw if actual_raw is not None and merged == actual else merged
        )
        return ProducedContent(
            content,
            format="yaml",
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
    if module_name == "grok":
        return _grok_factory()
    if module_name == "opencode":
        return _opencode_factory(repo)
    if module_name == "omp":
        return _omp_factory()
    if module_name == "pi":
        return _pi_factory(repo)
    try:
        return factories[module_name]
    except KeyError as exc:
        raise ConfigDeployError(
            f"strategy module {module_name} has no reviewed pure producer"
        ) from exc
