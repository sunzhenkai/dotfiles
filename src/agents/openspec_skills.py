#!/usr/bin/env python3
"""Install OpenSpec CLI skills into the shared ~/.agents/skills tree."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence

_SCRIPTS = Path(__file__).resolve().parent.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from layouts import (
    LAYOUTS,
    OPENSPEC_IDENTITY,
    SHARED_LAYOUT,
    SkillLayout,
    home_for_target,
    identity_prefix,
    layout_for_target,
    owner_prefix,
    skills_target,
)
from managed_runtime import (
    AgentRuntimeConflict,
    OnConflict,
    OnTakeover,
    adoptable_equivalent,
    apply_skills_plan,
    compile_skills_plan,
    on_conflict_from_env,
    on_takeover_from_env,
    skill_id_from_target,
)
from dotf_core.paths import dotf_state_dir

OPENSPEC_CACHE_DIRNAME = "openspec-skills-cache"
OPENSPEC_VERSION_TIMEOUT = 15
_POSITIONAL_RE = re.compile(r"\$\{\d+\}")


class OpenSpecSkillsError(RuntimeError):
    """OpenSpec skill generation or install failed."""


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def openspec_command() -> Optional[Path]:
    found = shutil.which("openspec")
    return Path(found) if found else None


def render_openspec_skill_bytes(skill_dir: Path, skill_id: str) -> bytes:
    """Keep CLI-generated SKILL.md bytes; do not re-render frontmatter."""
    source = skill_dir / "SKILL.md"
    content = source.read_bytes()
    if not content.endswith(b"\n"):
        content += b"\n"
    return content


def _inject_kiro_arguments(body: str) -> str:
    """Kiro slash skills only receive arguments through an explicit marker."""
    if "$ARGUMENTS" in body or _POSITIONAL_RE.search(body):
        return body
    return body.rstrip() + "\n\n$ARGUMENTS\n"


def render_openspec_kiro_skill_bytes(skill_dir: Path, skill_id: str) -> bytes:
    text = render_openspec_skill_bytes(skill_dir, skill_id).decode("utf-8")
    if not text.endswith("\n"):
        text += "\n"
    return _inject_kiro_arguments(text).encode("utf-8")


def renderers_for(layout: SkillLayout):
    return (
        render_openspec_kiro_skill_bytes if layout.render == "kiro" else render_openspec_skill_bytes
    )


def generate_openspec_skills(destination: Path, *, openspec: Path) -> Path:
    """Generate generic OpenSpec skills through the Cursor adapter.

    OpenSpec 1.x writes ``.cursor/skills`` and rejects ``--scope``; 2.x writes
    ``.agents/skills`` and only targets the project directory when
    ``--scope project`` is given (otherwise it installs globally). Try the 2.x
    form first and fall back to the 1.x form when the flag is unknown.
    """
    project = destination / "project"
    project.mkdir(parents=True)
    attempts = (
        [str(openspec), "init", "--tools", "cursor", "--scope", "project", str(project)],
        [str(openspec), "init", "--tools", "cursor", str(project)],
    )
    generated: Optional[Path] = None
    last_detail = ""
    for argv in attempts:
        completed = subprocess.run(argv, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            last_detail = (completed.stderr or completed.stdout or "openspec init failed").strip()
            continue
        for candidate in (project / ".cursor" / "skills", project / ".agents" / "skills"):
            if candidate.is_dir():
                generated = candidate
                break
        if generated is not None:
            break
    if generated is None:
        detail = last_detail or "openspec init --tools cursor did not create a skills directory"
        raise OpenSpecSkillsError(detail)
    skills = destination / "skills"
    skills.mkdir(parents=True)
    copied = 0
    for child in sorted(generated.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        # 1.x ships only openspec-*; 2.x adds the plain "openspec" entry skill.
        if child.name != "openspec" and not child.name.startswith("openspec-"):
            continue
        marker = child / "SKILL.md"
        if not marker.is_file() or marker.is_symlink():
            continue
        shutil.copytree(child, skills / child.name, symlinks=False)
        copied += 1
    if copied == 0:
        raise OpenSpecSkillsError("openspec init --tools cursor produced no openspec* skills")
    return skills


def _openspec_profile_sig(home: Optional[Path]) -> str:
    """Hash user OpenSpec config so profile/workflow changes invalidate the cache."""
    if home is None:
        return ""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    cfg_root = Path(xdg).expanduser() if xdg else home / ".config"
    cfg_file = cfg_root / "openspec" / "config.json"
    try:
        if cfg_file.is_file() and not cfg_file.is_symlink():
            return hashlib.sha256(cfg_file.read_bytes()).hexdigest()[:16]
    except OSError:
        pass
    return ""


def _openspec_cache_key(openspec: Path, *, home: Optional[Path] = None) -> Optional[str]:
    """Compute a cache key from `openspec --version`, resolved binary stat, and user profile config."""
    try:
        completed = subprocess.run(
            [str(openspec), "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=OPENSPEC_VERSION_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    version = (completed.stdout or completed.stderr or "").strip()
    if not version:
        return None
    profile_sig = _openspec_profile_sig(home)
    try:
        resolved = openspec.resolve()
        st = resolved.stat()
        sig = f"v2\0{version}\0{resolved}\0{st.st_mtime_ns}\0{st.st_size}\0{profile_sig}"
    except OSError:
        sig = f"v2\0{version}\0{openspec}\0{profile_sig}"
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:32]


def _is_valid_cached_skills(skills_dir: Path) -> bool:
    """Verify cached OpenSpec skills directory is symlink-free and non-empty."""
    try:
        if skills_dir.is_symlink() or not skills_dir.is_dir():
            return False
        found = 0
        for child in skills_dir.iterdir():
            if child.is_symlink() or not child.is_dir():
                return False
            if child.name != "openspec" and not child.name.startswith("openspec-"):
                return False
            marker = child / "SKILL.md"
            if marker.is_symlink() or not marker.is_file():
                return False
            for item in child.rglob("*"):
                st = item.lstat()
                if stat.S_ISLNK(st.st_mode):
                    return False
                if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                    return False
            found += 1
        return found > 0
    except OSError:
        return False


def _resolve_cached_openspec_skills(
    openspec: Path,
    *,
    home: Path,
    generate=generate_openspec_skills,
    cache_root: Optional[Path] = None,
    dry_run: bool = False,
) -> Optional[Path]:
    """Return cached OpenSpec skills dir, generating and atomically publishing on miss."""
    key = _openspec_cache_key(openspec, home=home)
    if key is None:
        return None
    root = cache_root if cache_root is not None else dotf_state_dir(home) / OPENSPEC_CACHE_DIRNAME
    if root.is_symlink():
        return None
    entry = root / key
    cached_skills = entry / "skills"
    if not entry.is_symlink() and _is_valid_cached_skills(cached_skills):
        return cached_skills
    if dry_run:
        return None

    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if entry.is_symlink():
            return None
        if entry.exists():
            shutil.rmtree(entry, ignore_errors=True)
        temporary = Path(tempfile.mkdtemp(prefix=".gen-", dir=root))
    except OSError:
        return None
    try:
        staged = temporary / "entry"
        staged.mkdir(mode=0o700)
        generated = generate(staged, openspec=openspec)
        if not _is_valid_cached_skills(generated):
            return None
        project_dir = staged / "project"
        if project_dir.exists():
            shutil.rmtree(project_dir, ignore_errors=True)
        # `openspec init` may create ~/.config/openspec/config.json on a fresh
        # HOME; re-compute the cache key so the next sync hits the cache.
        post_key = _openspec_cache_key(openspec, home=home) or key
        final_entry = root / post_key
        final_skills = final_entry / "skills"
        if final_entry.is_symlink():
            return None
        if final_entry != entry and final_entry.exists():
            shutil.rmtree(final_entry, ignore_errors=True)
        try:
            os.replace(staged, final_entry)
        except OSError:
            if not final_entry.is_symlink() and _is_valid_cached_skills(final_skills):
                return final_skills
            return None
        return final_skills
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _destination_specs(
    dest_roots: Optional[Sequence[Path]],
) -> tuple[tuple[SkillLayout, Path], ...]:
    """Explicit destinations keep their layout when recognisable, else shared."""
    if dest_roots is not None:
        return tuple(
            (layout_for_target(destination) or SHARED_LAYOUT, destination.expanduser().absolute())
            for destination in dest_roots
        )
    return tuple((layout, skills_target(layout)) for layout in LAYOUTS)


def _apply_generated(
    root: Path,
    source_root: Path,
    *,
    destination: Path,
    layout: SkillLayout,
    dry_run: bool,
    on_conflict: OnConflict = "backup",
    on_takeover: OnTakeover = "backup",
) -> int:
    home = home_for_target(destination)
    renderer = renderers_for(layout)
    owners = owner_prefix(layout, "openspec")
    identity = identity_prefix(layout, OPENSPEC_IDENTITY)
    print(f"==> openspec  {layout.key}  planning…", flush=True)
    plan = compile_skills_plan(
        root,
        renderer,
        home=home,
        target_root=destination,
        source_root=source_root,
        owner_prefix=owners,
        identity_prefix=identity,
        on_conflict=on_conflict,
        on_takeover=on_takeover,
    )

    adoptable = {item.target for item in adoptable_equivalent(plan)}
    blocking = [item for item in plan.conflicts if item.target not in adoptable]
    blocked = sorted({
        skill_id_from_target(item.target, destination) or "?"
        for item in blocking
    })
    write_ops = sum(
        1 for op in plan.operations
        if op.action in {"create", "update", "chmod"} or op.remediated
    )
    print(
        f"==> openspec  {layout.key}  {write_ops}↑ {len(adoptable)}adopt "
        f"{len(blocked)}✗  |  {len(plan.operations)} files",
        flush=True,
    )
    if blocked:
        print(f"  ✗ {', '.join(blocked)}", flush=True)
        for operation in blocking:
            print(
                f"  ✗ {operation.target}: {operation.conflict or 'conflict'}",
                flush=True,
            )

    if dry_run:
        return 1 if blocked else 0

    try:
        result = apply_skills_plan(plan, renderer)
    except AgentRuntimeConflict as exc:
        print(f"error: openspec skills: {exc}", file=sys.stderr)
        return 1
    skipped = result.skipped_skills
    print(
        f"  done openspec ({layout.key}): changed={result.changed} "
        f"pruned={result.pruned} unchanged={result.unchanged}"
        + (f" skipped={','.join(skipped)}" if skipped else ""),
        flush=True,
    )
    return 1 if skipped else 0


def install_openspec_skills(
    root: Path,
    *,
    dry_run: bool = False,
    dest_root: Optional[Path] = None,
    dest_roots: Optional[Sequence[Path]] = None,
    generate=generate_openspec_skills,
    openspec: Optional[Path] = None,
    on_conflict: OnConflict | None = None,
    on_takeover: OnTakeover | None = None,
) -> int:
    """Generate OpenSpec skills with --tools agents and install them globally."""
    command = openspec if openspec is not None else openspec_command()
    if command is None:
        print("warning: openspec CLI 未安装，跳过全局 OpenSpec skills（dotf npm -i）", file=sys.stderr)
        return 0
    policy = on_conflict if on_conflict is not None else on_conflict_from_env()
    takeover = on_takeover if on_takeover is not None else on_takeover_from_env()

    # Defense in depth: reject any local agents/skills/<id>/ dir named like an
    # OpenSpec CLI skill so generated openspec* skills never collide with repo sources.
    declared: set[str] = set()
    skills_root = root / "agents" / "skills"
    if skills_root.is_dir():
        declared = {
            path.name
            for path in skills_root.iterdir()
            if path.is_dir() and (path / "SKILL.md").is_file()
        }
    overlap = sorted(item for item in declared if item == "openspec" or item.startswith("openspec-"))
    if overlap:
        print(
            "error: first-party skills overlap OpenSpec CLI skills: " + ", ".join(overlap),
            file=sys.stderr,
        )
        return 1

    destinations = (
        _destination_specs((dest_root,))
        if dest_root is not None
        else _destination_specs(dest_roots)
    )
    def _apply_all(source_root: Path) -> int:
        rc = 0
        for layout, destination in destinations:
            step = _apply_generated(
                root,
                source_root,
                destination=destination,
                layout=layout,
                dry_run=dry_run,
                on_conflict=policy,
                on_takeover=takeover,
            )
            rc = max(rc, step)
        return rc

    try:
        if generate is generate_openspec_skills and destinations:
            cache_home = home_for_target(destinations[0][1])
            cached_source = _resolve_cached_openspec_skills(
                command, home=cache_home, generate=generate, dry_run=dry_run
            )
            if cached_source is not None:
                return _apply_all(cached_source)

        with tempfile.TemporaryDirectory(prefix="dotf-openspec-") as temporary:
            return _apply_all(generate(Path(temporary), openspec=command))
    except (OpenSpecSkillsError, AgentRuntimeConflict, OSError, ValueError) as exc:
        print(f"error: openspec skills: {exc}", file=sys.stderr)
        return 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install OpenSpec CLI skills into every managed runtime layout"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--on-conflict", choices=("block", "backup"), default=None)
    parser.add_argument("--takeover", choices=("skip", "backup"), default=None, dest="on_takeover")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--root", type=Path, default=None)
    args = parser.parse_args(argv)
    root = args.root.resolve() if args.root else repo_root()
    return install_openspec_skills(
        root,
        dry_run=args.dry_run,
        on_conflict=args.on_conflict,
        on_takeover=args.on_takeover,
    )


if __name__ == "__main__":
    raise SystemExit(main())
