#!/usr/bin/env python3
"""Strict audited third-party skill lock, staged acquisition, and verification."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from ensure_pyyaml import ensure_yaml

_yaml = ensure_yaml()
LOCK_VERSION = 1
LOCK_KIND = "third-party-skills-lock"
REVISION = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
SPDX = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*")
GIT_TIMEOUT_SECONDS = 180
CACHE_DIRNAME = "third-party-checkouts"
# A relock refetches every changed source, so one flaky network moment must not
# fail the whole stage: retry `git fetch` with backoff before reporting.
FETCH_ATTEMPTS = 3
FETCH_RETRY_SECONDS = (1.0, 4.0)
MAX_FETCH_WORKERS = 3
SOURCE_MARKER = "dotf-source"
SEED_REF = "refs/dotf/cached"
DETAIL_LIMIT = 300




class _UniqueLoader(_yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ThirdPartyLockError(f"duplicate lock key: {key}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor(
    _yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _unique_mapping,
)
class ThirdPartyLockError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class LicenseLock:
    spdx: str
    file: str
    hash: str


@dataclass(frozen=True, slots=True)
class AuditLock:
    status: str
    date: str
    tool: str
    evidence: str


@dataclass(frozen=True, slots=True)
class LockedSkill:
    id: str
    source: str
    revision: str
    subdirectory: str
    content_hash: str
    license: LicenseLock
    audit: AuditLock


@dataclass(frozen=True, slots=True)
class ThirdPartyLock:
    schema_version: int
    kind: str
    skills: tuple[LockedSkill, ...]
    digest: str


Run = Callable[..., subprocess.CompletedProcess[str]]


def _mapping(value: Any, label: str, keys: set[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise ThirdPartyLockError(f"{label} has missing or unknown keys")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ThirdPartyLockError(f"{label} must be a non-empty string")
    return value


def _relative(value: Any, label: str) -> str:
    text = _text(value, label)
    path = PurePosixPath(text)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ThirdPartyLockError(f"{label} must be a safe relative path")
    return text


def _https_source(value: Any) -> str:
    source = _text(value, "source")
    parsed = urlparse(source)
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.query or parsed.fragment:
        raise ThirdPartyLockError("source must be an externally verifiable GitHub HTTPS URL")
    if len([part for part in parsed.path.split("/") if part]) != 2:
        raise ThirdPartyLockError("source must identify one GitHub repository")
    return source


def load_lock(path: Path) -> ThirdPartyLock:
    try:
        raw_bytes = path.read_bytes()
        raw = _yaml.load(raw_bytes.decode("utf-8"), Loader=_UniqueLoader)
    except (OSError, UnicodeError, _yaml.YAMLError) as exc:
        raise ThirdPartyLockError(f"cannot read third-party lock: {path}") from exc
    root = _mapping(raw, "third-party lock", {"schema_version", "kind", "skills"})
    if root["schema_version"] != LOCK_VERSION or isinstance(root["schema_version"], bool):
        raise ThirdPartyLockError("unsupported third-party lock schema_version")
    if root["kind"] != LOCK_KIND:
        raise ThirdPartyLockError("invalid third-party lock kind")
    if not isinstance(root["skills"], list):
        raise ThirdPartyLockError("third-party lock skills must be an array")
    skills: list[LockedSkill] = []
    seen: set[str] = set()
    for index, item in enumerate(root["skills"]):
        entry = _mapping(item, f"skills[{index}]", {
            "id", "source", "revision", "subdirectory", "content_hash", "license", "audit",
        })
        skill_id = _relative(entry["id"], f"skills[{index}].id")
        if "/" in skill_id or skill_id in seen:
            raise ThirdPartyLockError("third-party skill ids must be unique path components")
        seen.add(skill_id)
        revision = _text(entry["revision"], "revision")
        content_hash = _text(entry["content_hash"], "content_hash")
        if REVISION.fullmatch(revision) is None:
            raise ThirdPartyLockError("revision must be a full immutable 40-character commit id")
        if SHA256.fullmatch(content_hash) is None:
            raise ThirdPartyLockError("content_hash must be a lowercase sha256")
        license_raw = _mapping(entry["license"], "license", {"spdx", "file", "hash"})
        spdx = _text(license_raw["spdx"], "license.spdx")
        license_hash = _text(license_raw["hash"], "license.hash")
        if SPDX.fullmatch(spdx) is None or SHA256.fullmatch(license_hash) is None:
            raise ThirdPartyLockError("license requires SPDX id and lowercase file sha256")
        audit_raw = _mapping(entry["audit"], "audit", {"status", "date", "tool", "evidence"})
        if audit_raw["status"] != "approved":
            raise ThirdPartyLockError("third-party audit status must be approved")
        audit_date = _text(audit_raw["date"], "audit.date")
        try:
            date.fromisoformat(audit_date)
        except ValueError as exc:
            raise ThirdPartyLockError("audit.date must be ISO-8601") from exc
        evidence = _text(audit_raw["evidence"], "audit.evidence")
        parsed_evidence = urlparse(evidence)
        if parsed_evidence.scheme != "https" or not parsed_evidence.hostname:
            raise ThirdPartyLockError("audit.evidence must be an external HTTPS URL")
        skills.append(LockedSkill(
            id=skill_id,
            source=_https_source(entry["source"]),
            revision=revision,
            subdirectory=_relative(entry["subdirectory"], "subdirectory"),
            content_hash=content_hash,
            license=LicenseLock(spdx, _relative(license_raw["file"], "license.file"), license_hash),
            audit=AuditLock("approved", audit_date, _text(audit_raw["tool"], "audit.tool"), evidence),
        ))
    return ThirdPartyLock(LOCK_VERSION, LOCK_KIND, tuple(skills), hashlib.sha256(raw_bytes).hexdigest())


def tree_hash(directory: Path) -> str:
    """Hash names, executable bits, and bytes in stable UTF-8 path order; reject links/special files."""
    digest = hashlib.sha256()
    if directory.is_symlink() or not directory.is_dir():
        raise ThirdPartyLockError("acquired skill is not a real directory")
    entries = sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).as_posix().encode("utf-8"))
    for path in entries:
        relative = path.relative_to(directory).as_posix()
        item = path.lstat()
        if stat.S_ISLNK(item.st_mode):
            raise ThirdPartyLockError(f"acquired skill contains symlink: {relative}")
        if stat.S_ISDIR(item.st_mode):
            digest.update(b"d\0" + relative.encode("utf-8") + b"\0")
        elif stat.S_ISREG(item.st_mode):
            executable = b"x" if item.st_mode & 0o111 else b"-"
            digest.update(b"f\0" + relative.encode("utf-8") + b"\0" + executable + b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        else:
            raise ThirdPartyLockError(f"acquired skill contains unsupported file type: {relative}")
    return digest.hexdigest()


def verify_checkout(
    lock: LockedSkill,
    checkout: Path,
    revision: str,
    *,
    verified_licenses: set[tuple[str, str]] | None = None,
) -> Path:
    if revision != lock.revision:
        raise ThirdPartyLockError(f"{lock.id}: acquired revision does not match lock")
    license_key = (lock.license.file, lock.license.hash)
    if verified_licenses is None or license_key not in verified_licenses:
        license_path = checkout / lock.license.file
        try:
            license_path.relative_to(checkout)
        except ValueError as exc:
            raise ThirdPartyLockError(f"{lock.id}: license path escapes checkout") from exc
        if license_path.is_symlink() or not license_path.is_file():
            raise ThirdPartyLockError(f"{lock.id}: locked license file is missing or unsafe")
        if hashlib.sha256(license_path.read_bytes()).hexdigest() != lock.license.hash:
            raise ThirdPartyLockError(f"{lock.id}: license hash does not match lock")
        if verified_licenses is not None:
            verified_licenses.add(license_key)
    skill = checkout / lock.subdirectory
    try:
        skill.relative_to(checkout)
    except ValueError as exc:
        raise ThirdPartyLockError(f"{lock.id}: skill path escapes checkout") from exc
    if tree_hash(skill) != lock.content_hash:
        raise ThirdPartyLockError(f"{lock.id}: content hash does not match lock")
    if not (skill / "SKILL.md").is_file() or (skill / "SKILL.md").is_symlink():
        raise ThirdPartyLockError(f"{lock.id}: verified skill lacks a safe SKILL.md")
    return skill


def _failure_detail(proc: subprocess.CompletedProcess[str]) -> str:
    """One line of git's own diagnostic: the last non-empty stderr (or stdout) line."""
    for stream in (proc.stderr, proc.stdout):
        lines = [line.strip() for line in (stream or "").splitlines() if line.strip()]
        if lines:
            detail = lines[-1]
            return detail if len(detail) <= DETAIL_LIMIT else detail[:DETAIL_LIMIT] + "…"
    return "no output"


def _git(
    args: Sequence[str],
    *,
    cwd: Path,
    run: Run,
    timeout: int = GIT_TIMEOUT_SECONDS,
    attempts: int = 1,
) -> str:
    """Run one git command; `attempts` > 1 retries transient network failures."""
    subcommand = args[1] if len(args) > 1 else "command"
    detail = "no attempt was made"
    for attempt in range(1, attempts + 1):
        try:
            proc = run(
                list(args),
                cwd=str(cwd),
                text=True,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ThirdPartyLockError(f"git {subcommand} timed out after {timeout}s") from exc
        if proc.returncode == 0:
            return proc.stdout.strip()
        detail = f"exit {proc.returncode}: {_failure_detail(proc)}"
        if attempt < attempts:
            time.sleep(FETCH_RETRY_SECONDS[min(attempt, len(FETCH_RETRY_SECONDS)) - 1])
    raise ThirdPartyLockError(f"git {subcommand} failed ({detail})")


def _cache_root(cache: Path | None) -> Path:
    if cache is not None:
        return cache.expanduser().absolute()
    from dotf_core.paths import dotf_state_dir

    return dotf_state_dir() / CACHE_DIRNAME


def _cache_entry(root: Path, source: str, revision: str) -> Path:
    key = hashlib.sha256(f"{source}\0{revision}".encode("utf-8")).hexdigest()
    return root / key


def _at_revision(checkout: Path, revision: str, *, run: Run) -> bool:
    try:
        return _git(["git", "rev-parse", "HEAD"], cwd=checkout, run=run) == revision
    except ThirdPartyLockError:
        return False


def _grouped(skills: Sequence[LockedSkill]) -> list[tuple[str, str, list[LockedSkill]]]:
    """Group lock entries by source and revision, keeping lock order."""
    groups: dict[tuple[str, str], list[LockedSkill]] = {}
    for item in skills:
        groups.setdefault((item.source, item.revision), []).append(item)
    return [(source, revision, items) for (source, revision), items in groups.items()]


def _pattern(path: str) -> str:
    """Render one sparse-checkout pattern for an exact repository path."""
    escaped = "".join("\\" + char if char in "*?[]!\\#" else char for char in path)
    return f"/{escaped}"


def _patterns(items: Sequence[LockedSkill]) -> list[str]:
    wanted = {_pattern(item.license.file) for item in items}
    wanted.update(_pattern(item.subdirectory + "/") for item in items)
    return sorted(wanted)


def _select(checkout: Path, items: Sequence[LockedSkill], *, run: Run) -> None:
    """Restrict the working tree to the locked license files and skill directories."""
    _git(["git", "sparse-checkout", "set", "--no-cone", *_patterns(items)], cwd=checkout, run=run)


def _checkout(checkout: Path, revision: str, *, run: Run) -> None:
    _git(["git", "checkout", "--quiet", "--force", "--detach", revision], cwd=checkout, run=run)
    if not _at_revision(checkout, revision, run=run):
        raise ThirdPartyLockError("checkout does not sit at the locked revision")


def _write_source_marker(checkout: Path, source: str) -> None:
    try:
        (checkout / ".git" / SOURCE_MARKER).write_text(source + "\n", encoding="utf-8")
    except OSError:
        pass


def _read_origin_url(git_dir: Path) -> str | None:
    """Read the origin remote URL from marker or `.git/config` without spawning git."""
    marker = git_dir / SOURCE_MARKER
    try:
        if marker.is_file() and not marker.is_symlink():
            text = marker.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    config = git_dir / "config"
    try:
        if not config.is_file() or config.is_symlink():
            return None
        in_origin = False
        for raw_line in config.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_origin = line == '[remote "origin"]'
                continue
            if in_origin and "=" in line:
                key, _, value = line.partition("=")
                if key.strip().lower() == "url":
                    return value.strip()
    except OSError:
        return None
    return None


def _is_partial_clone(git_dir: Path) -> bool:
    """Detect legacy `--filter=blob:none` checkouts so promisor config is not propagated."""
    pack_dir = git_dir / "objects" / "pack"
    try:
        if pack_dir.is_dir() and any(pack_dir.glob("*.promisor")):
            return True
        config = git_dir / "config"
        if config.is_file() and not config.is_symlink():
            text = config.read_text(encoding="utf-8", errors="replace")
            if "promisor" in text or "partialclonefilter" in text:
                return True
    except OSError:
        return True
    return False


def _read_detached_head(git_dir: Path) -> str | None:
    head = git_dir / "HEAD"
    try:
        if not head.is_file() or head.is_symlink():
            return None
        value = head.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if REVISION.fullmatch(value) else None


def _find_source_seed(root: Path, source: str, exclude: Path) -> tuple[Path, str] | None:
    """Return `(checkout_dir, revision)` of the newest non-partial cached checkout for `source`."""
    if not root.is_dir() or root.is_symlink():
        return None
    candidates: list[tuple[int, Path]] = []
    try:
        for child in root.iterdir():
            if child == exclude or child.name.startswith("."):
                continue
            try:
                st = child.lstat()
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            candidates.append((st.st_mtime_ns, child))
    except OSError:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, candidate in candidates:
        git_dir = candidate / ".git"
        try:
            if git_dir.is_symlink() or not git_dir.is_dir():
                continue
        except OSError:
            continue
        if _read_origin_url(git_dir) != source:
            continue
        if _is_partial_clone(git_dir):
            continue
        seed_rev = _read_detached_head(git_dir)
        if seed_rev:
            return candidate, seed_rev
    return None


def _fetch_checkout(
    source: str,
    revision: str,
    items: Sequence[LockedSkill],
    destination: Path,
    *,
    run: Run,
) -> None:
    """Materialize one repository revision in a single shallow fetch with sparse checkout."""
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    _git(["git", "init", "--quiet"], cwd=destination, run=run)
    _git(["git", "remote", "add", "origin", source], cwd=destination, run=run)
    _git(["git", "sparse-checkout", "init", "--no-cone"], cwd=destination, run=run)
    _select(destination, items, run=run)
    _git(
        ["git", "fetch", "--quiet", "--depth=1", "origin", revision],
        cwd=destination,
        run=run,
        attempts=FETCH_ATTEMPTS,
    )
    _checkout(destination, revision, run=run)
    _write_source_marker(destination, source)


def _fetch_checkout_incremental(
    source: str,
    revision: str,
    items: Sequence[LockedSkill],
    destination: Path,
    seed_dir: Path,
    seed_rev: str,
    *,
    run: Run,
) -> None:
    """Seed `.git` from an older same-source checkout so `git fetch` transfers only deltas."""
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    shutil.copytree(seed_dir / ".git", destination / ".git", symlinks=False)
    stale_index = destination / ".git" / "index"
    if stale_index.exists() or stale_index.is_symlink():
        stale_index.unlink()
    _git(["git", "remote", "set-url", "origin", source], cwd=destination, run=run)
    _git(["git", "update-ref", SEED_REF, seed_rev], cwd=destination, run=run)
    _git(["git", "sparse-checkout", "init", "--no-cone"], cwd=destination, run=run)
    _select(destination, items, run=run)
    _git(
        ["git", "fetch", "--quiet", "--depth=1", "origin", revision],
        cwd=destination,
        run=run,
        attempts=FETCH_ATTEMPTS,
    )
    _checkout(destination, revision, run=run)
    try:
        _git(["git", "update-ref", "-d", SEED_REF], cwd=destination, run=run)
    except ThirdPartyLockError:
        pass
    _write_source_marker(destination, source)


def _paths_materialized(checkout: Path, items: Sequence[LockedSkill]) -> bool:
    """Fast check for warm cache hits: avoid spawning git when all locked paths exist."""
    for item in items:
        lic = checkout / item.license.file
        marker = checkout / item.subdirectory / "SKILL.md"
        if lic.is_symlink() or not lic.is_file():
            return False
        if marker.is_symlink() or not marker.is_file():
            return False
    return True


def _obtain_checkout(
    source: str,
    revision: str,
    items: Sequence[LockedSkill],
    root: Path,
    *,
    run: Run,
) -> Path:
    """Return a checkout of the locked revision, reusing a cached one without network."""
    entry = _cache_entry(root, source, revision)
    if entry.is_dir() and not entry.is_symlink():
        if _paths_materialized(entry, items):
            return entry
        if _at_revision(entry, revision, run=run):
            _select(entry, items, run=run)
            _checkout(entry, revision, run=run)
            return entry
    if root.is_symlink():
        raise ThirdPartyLockError("checkout cache directory is a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if entry.is_symlink():
        raise ThirdPartyLockError("checkout cache entry is a symlink")
    if entry.exists():
        shutil.rmtree(entry, ignore_errors=True)
    temporary = Path(tempfile.mkdtemp(prefix=".fetch-", dir=root))
    try:
        staged = temporary / "checkout"
        seed = _find_source_seed(root, source, entry)
        fetched = False
        if seed is not None:
            seed_dir, seed_rev = seed
            try:
                _fetch_checkout_incremental(
                    source, revision, items, staged, seed_dir, seed_rev, run=run
                )
                fetched = True
            except (ThirdPartyLockError, OSError):
                shutil.rmtree(staged, ignore_errors=True)
        if not fetched:
            _fetch_checkout(source, revision, items, staged, run=run)
        try:
            os.replace(staged, entry)
        except OSError as exc:
            if not (entry.is_dir() and _at_revision(entry, revision, run=run)):
                raise ThirdPartyLockError(f"{source}: cannot publish a checkout") from exc
            _select(entry, items, run=run)
            _checkout(entry, revision, run=run)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return entry


def warm_checkout_cache(
    source: str,
    revision: str,
    checkout: Path,
    *,
    cache: Path | None = None,
) -> Path | None:
    """Best-effort populate the third-party checkout cache from an existing checkout."""
    try:
        root = _cache_root(cache)
        if root.is_symlink():
            return None
        entry = _cache_entry(root, source, revision)
        if entry.is_symlink():
            return None
        if entry.is_dir():
            return entry
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".warm-", dir=root))
        try:
            staged = temporary / "checkout"
            shutil.copytree(checkout, staged, symlinks=True)
            _write_source_marker(staged, source)
            os.replace(staged, entry)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        return entry
    except OSError:
        return None


def resolve_locked_skills(
    lock: ThirdPartyLock,
    *,
    run: Run = subprocess.run,
    cache: Path | None = None,
) -> dict[str, Path]:
    """Ensure every lock entry is cached and verified; return `{skill_id: verified_dir}`."""
    cache_root = _cache_root(cache)
    groups = _grouped(lock.skills)
    checkouts: dict[tuple[str, str], Path] = {}
    misses: list[tuple[str, str, list[LockedSkill]]] = []
    for source, revision, items in groups:
        entry = _cache_entry(cache_root, source, revision)
        if entry.is_dir() and not entry.is_symlink() and _paths_materialized(entry, items):
            checkouts[(source, revision)] = entry
        else:
            misses.append((source, revision, items))

    if len(misses) == 1:
        source, revision, items = misses[0]
        checkouts[(source, revision)] = _obtain_checkout(
            source, revision, items, cache_root, run=run
        )
    elif len(misses) > 1:
        if cache_root.is_symlink():
            raise ThirdPartyLockError("checkout cache directory is a symlink")
        cache_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        workers = min(MAX_FETCH_WORKERS, len(misses))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                (
                    source,
                    revision,
                    pool.submit(_obtain_checkout, source, revision, items, cache_root, run=run),
                )
                for source, revision, items in misses
            ]
            for source, revision, future in futures:
                checkouts[(source, revision)] = future.result()

    resolved: dict[str, Path] = {}
    for source, revision, items in groups:
        checkout = checkouts[(source, revision)]
        verified_licenses: set[tuple[str, str]] = set()
        for item in items:
            resolved[item.id] = verify_checkout(
                item, checkout, revision, verified_licenses=verified_licenses
            )
    return resolved


def acquire_all(
    lock: ThirdPartyLock,
    destination: Path,
    *,
    run: Run = subprocess.run,
    cache: Path | None = None,
) -> Path:
    """Acquire every lock entry into private staging and verify all before returning."""
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    skills_root = destination / "skills"
    skills_root.mkdir(mode=0o700)
    for skill_id, verified in resolve_locked_skills(lock, run=run, cache=cache).items():
        shutil.copytree(verified, skills_root / skill_id, symlinks=False)
    return skills_root
