#!/usr/bin/env python3
"""In-process plan validator and executor.

Replaces the bash subprocess storm in scripts/run_plan.sh: plan validation,
dependency blocking, journal checkpointing, terminal sanitization, progress
rendering, L0 doctor, generic registry config/deconfig, and skill desired ops
all execute inside one Python process. Subprocesses are spawned only for real
shell handlers (install.sh, uninstall.sh, custom config.sh/deconfig.sh, and
explicit --deep L1 doctor.sh).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotf_core import (  # noqa: E402
    backup,
    config_deploy,
    config_handler,
    execution_state,
    modules_state,
    plan_protocol,
    planner,
    progress,
    registry as modules,
    summary,
    term,
)
from dotf_core.sanitize import sanitize_for_json, sanitize_for_terminal  # noqa: E402
from dotf_core.schemas import SchemaError  # noqa: E402

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_VALID_RESULT_STATUSES = frozenset({"changed", "unchanged", "skipped", "failed"})


class _InterruptedRun(BaseException):
    def __init__(self, exit_code: int) -> None:
        super().__init__(f"interrupted ({exit_code})")
        self.exit_code = exit_code


class _LineWriter(io.TextIOBase):
    """Stream adapter that flushes complete lines directly into an action sink."""

    def __init__(self, emit_line) -> None:
        self._emit = emit_line
        self._buf = ""

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit(line)
        return len(s)

    def flush(self) -> None:
        if self._buf:
            self._emit(self._buf)
            self._buf = ""


class _ActionSink:
    """In-process replacement for sanitize-stream | dotf_core.progress."""

    def __init__(
        self,
        *,
        human_out: TextIO,
        progress_stream: TextIO,
        total_actions: int,
        index: int,
        module: str,
        action: str,
        quiet: bool,
        drop_result: bool,
        animate: bool = True,
    ) -> None:
        self.human_out = human_out
        self.quiet = quiet
        self.drop_result = drop_result
        self.captured_lines: list[str] = []
        self.handler_result: summary.Outcome | None = None
        self.state = progress.ProgressState(
            total_actions=max(1, total_actions),
            index=max(1, index),
            module=module,
            action=action,
        )
        self.renderer = progress.ProgressRenderer(
            progress_stream,
            enabled=quiet,
            animate=animate,
        )
        self.result_color = term.color_mode(stream=human_out)
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.renderer.start()
            self.renderer.update(self.state)
            self._started = True

    def stop(self) -> None:
        if self._started:
            self.renderer.stop()
            self.renderer.clear()
            self._started = False

    def feed_line(self, raw_line: str) -> None:
        line = sanitize_for_terminal(raw_line.rstrip("\r\n"))
        if line.startswith("RESULT\t"):
            parsed = summary.parse_result(line)
            if parsed is not None and parsed.status in _VALID_RESULT_STATUSES:
                self.handler_result = parsed
            return

        self.captured_lines.append(line)
        prog = progress.parse_progress(line + "\n")
        if prog is not None:
            self.state.stage, self.state.stage_done, self.state.stage_total = prog
            self.renderer.update(self.state)
            return

        if self.quiet:
            if line.startswith(progress.WARNING_PREFIX):
                self.renderer.clear()
                self.human_out.write(
                    term.paint(term.SYMBOLS["warn"], "warn", self.result_color)
                    + "  "
                    + line[len(progress.WARNING_PREFIX) :]
                    + "\n"
                )
                self.human_out.flush()
            return

        self.human_out.write(line + "\n")
        self.human_out.flush()

    def finish_outcome(self, outcome: summary.Outcome, *, quiet_result: bool) -> None:
        normalized = (
            f"RESULT\t{outcome.status}\t{outcome.module}\t{outcome.action}"
            f"\t{outcome.duration_ms}\t{outcome.exit_code}\t{outcome.reason}"
        )
        if self.quiet:
            if outcome.status in summary.PERMANENT_STATUSES:
                self.renderer.freeze()
                self.renderer.clear()
                self.human_out.write(summary.permanent_line(outcome, self.result_color) + "\n")
                self.human_out.flush()
            self.stop()
            return

        self.stop()
        if not self.drop_result:
            self.human_out.write(normalized + "\n")
            self.human_out.flush()
        if not quiet_result:
            if outcome.status == "failed":
                sys.stderr.write(
                    f"✗ {outcome.action} {outcome.module} → failed "
                    f"({outcome.duration_ms}ms) {outcome.reason}\n"
                )
                sys.stderr.flush()
            else:
                self.human_out.write(
                    f"✓ {outcome.action} {outcome.module} → {outcome.status} "
                    f"({outcome.duration_ms}ms) {outcome.reason}\n"
                )
                self.human_out.flush()

    def replay_failure_tail(self, module: str, action: str) -> None:
        if not self.quiet:
            return
        tail = [
            line
            for line in self.captured_lines
            if line.strip() and not line.startswith(("RESULT\t", "PROGRESS\t"))
        ][-25:]
        if not tail:
            return
        sys.stderr.write(f"  日志尾部 ({module}/{action}):\n")
        for line in tail:
            sys.stderr.write(f"    {line}\n")
        sys.stderr.flush()


def _mark_loaded(module: str, action: str, path_label: str) -> None:
    log_path = os.environ.get("DOTF_LOAD_LOG", "")
    if not log_path:
        return
    with open(log_path, "a", encoding="utf-8") as stream:
        stream.write(f"{module}\t{action}\t{path_label}\n")


def _expand_user_path(raw: str, home: str) -> Path:
    text = raw
    if text == "~":
        text = home
    elif text.startswith("~/"):
        text = os.path.join(home, text[2:])
    env_map = {
        "HOME": home,
        "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"),
        "XDG_STATE_HOME": os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state"),
        "XDG_CACHE_HOME": os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"),
    }
    for key, value in env_map.items():
        text = text.replace(f"${{{key}}}", value).replace(f"${key}", value)
    return Path(text)


def _is_mise_shim(path: Path, home: str) -> bool:
    data_dir = os.environ.get("MISE_DATA_DIR") or os.path.join(home, ".local", "share", "mise")
    shims_prefix = os.path.join(data_dir, "shims") + os.sep
    return str(path).startswith(shims_prefix)


def _resolve_bin_l0(bin_name: str, home: str) -> tuple[str | None, str | None, bool]:
    """Resolve executable across PATH, skipping stale mise shims.

    Returns (resolved_path, first_raw_hit, hit_stale_mise_shim).
    """
    path_env = os.environ.get("PATH", "")
    first_raw: str | None = None
    stale_shim: str | None = None
    mise_bin = shutil.which("mise")

    for entry in path_env.split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / bin_name
        try:
            exists = candidate.exists()
            is_link = candidate.is_symlink()
        except OSError:
            continue
        if not exists and not is_link:
            continue

        if first_raw is None:
            first_raw = str(candidate)

        if not exists or candidate.is_dir() or not os.access(candidate, os.X_OK):
            continue

        if _is_mise_shim(candidate, home):
            if mise_bin:
                try:
                    proc = subprocess.run(
                        [mise_bin, "which", bin_name],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    resolved = proc.stdout.strip()
                    if proc.returncode == 0 and resolved and os.path.isfile(resolved) and os.access(resolved, os.X_OK):
                        return resolved, str(candidate), False
                except OSError:
                    pass
            if stale_shim is None:
                stale_shim = str(candidate)
            continue

        return str(candidate), str(candidate), False

    if stale_shim is not None:
        return None, stale_shim, True
    return None, first_raw, False


def _doctor_line(status: str, message: str, *, color_enabled: bool) -> str:
    style = {"pass": "ok", "fail": "err", "warn": "warn"}.get(status, "dim")
    return f"{term.paint(status, style, color_enabled)}  {message}"


def _doctor_tip(message: str, *, color_enabled: bool) -> str:
    return f"      {term.paint('建议: ' + message, 'dim', color_enabled)}"


def _map_doctor_status(lines: list[str]) -> tuple[str, str, int]:
    has_fail = has_warn = has_pass = has_skip = False
    for raw in lines:
        plain = _ANSI_RE.sub("", raw)
        if re.match(r"^fail\s", plain):
            has_fail = True
        elif re.match(r"^warn\s", plain):
            has_warn = True
        elif re.match(r"^pass\s", plain):
            has_pass = True
        elif re.match(r"^skip\s", plain):
            has_skip = True
    if has_fail:
        return "failed", "doctor reported fail", 1
    if has_pass and not has_warn and not has_skip:
        return "unchanged", "doctor all pass", 0
    if has_skip and not has_pass and not has_warn:
        return "skipped", "doctor skipped", 0
    return "unchanged", "doctor pass/warn/skip", 0


def _run_doctor_l0(
    module: str,
    mod_record: dict[str, Any] | None,
    sink: _ActionSink,
    *,
    home: str,
    color_enabled: bool,
) -> int:
    failed = 0
    header = f"doctor ({module}) — L0"
    if color_enabled:
        header = term.paint(term.paint(header, "dim", True), "bold", True)
    sink.feed_line(header)

    if module == "agents":
        from agents import managed_status

        result = managed_status.inspect_agents_manifest(home=Path(home))
        if result.status == "unchanged":
            sink.feed_line(_doctor_line("pass", f"config: {result.message}", color_enabled=color_enabled))
        else:
            level = "warn" if result.status == "missing" else "fail"
            sink.feed_line(_doctor_line(level, f"config: {result.message}", color_enabled=color_enabled))
            if level == "fail":
                failed = 1
    elif mod_record is not None and modules.has_config(mod_record):
        cfg = mod_record.get("config")
        targets: list[tuple[str, str]] = []
        if isinstance(cfg, dict):
            raw_target = cfg.get("target")
            targets.append(("config", str(raw_target) if raw_target else ""))
        for extra_cfg in modules.module_extra_configs(mod_record):
            cfg_id = str(extra_cfg.get("id") or "extra")
            raw_target = extra_cfg.get("target")
            if raw_target:
                targets.append((f"config ({cfg_id})", str(raw_target)))

        for scope, raw_target in targets:
            if not raw_target:
                sink.feed_line(_doctor_line("skip", f"{scope}: 无 target 字段", color_enabled=color_enabled))
                continue
            target = _expand_user_path(raw_target, home)
            if target.exists() or target.is_symlink():
                if target.is_symlink() and not target.exists():
                    sink.feed_line(
                        _doctor_line("fail", f"{scope}: 目标为损坏的 symlink → {target}", color_enabled=color_enabled)
                    )
                    sink.feed_line(_doctor_tip(f"dotf {module} -c", color_enabled=color_enabled))
                    failed = 1
                else:
                    sink.feed_line(
                        _doctor_line("pass", f"{scope}: 目标存在 → {target}", color_enabled=color_enabled)
                    )
            else:
                sink.feed_line(
                    _doctor_line("fail", f"{scope}: 目标不存在 → {target}", color_enabled=color_enabled)
                )
                sink.feed_line(_doctor_tip(f"dotf {module} -c", color_enabled=color_enabled))
                failed = 1

    if mod_record is not None and modules.has_install(mod_record):
        bin_name = str(mod_record.get("bin") or "").strip()
        if bin_name:
            resolved, raw_hit, is_stale_shim = _resolve_bin_l0(bin_name, home)
            if resolved:
                sink.feed_line(
                    _doctor_line("pass", f"install: PATH 中找到 '{bin_name}' ({resolved})", color_enabled=color_enabled)
                )
            else:
                if raw_hit and is_stale_shim:
                    sink.feed_line(
                        _doctor_line(
                            "fail",
                            f"install: '{bin_name}' 命中失效 mise shim ({raw_hit})，当前激活版本未提供该命令",
                            color_enabled=color_enabled,
                        )
                    )
                elif raw_hit:
                    sink.feed_line(
                        _doctor_line(
                            "fail",
                            f"install: '{bin_name}' 不可执行或为悬空链接 ({raw_hit})",
                            color_enabled=color_enabled,
                        )
                    )
                else:
                    sink.feed_line(
                        _doctor_line("fail", f"install: PATH 中未找到 '{bin_name}'", color_enabled=color_enabled)
                    )
                sink.feed_line(_doctor_tip(f"dotf {module} -i", color_enabled=color_enabled))
                failed = 1
        else:
            resolved, _, _ = _resolve_bin_l0(module, home)
            if resolved:
                sink.feed_line(
                    _doctor_line("pass", f"install: PATH 中找到 '{module}' ({resolved})", color_enabled=color_enabled)
                )
            else:
                sink.feed_line(
                    _doctor_line(
                        "skip",
                        f"install: 未声明 bin，且无法判定命令名（尝试过 '{module}'）",
                        color_enabled=color_enabled,
                    )
                )

    if failed == 0:
        sink.feed_line(f"{term.paint('✓', 'ok', color_enabled)} doctor ({module}) L0 通过")
    else:
        sink.feed_line(f"{term.paint('✗', 'err', color_enabled)} doctor ({module}) L0 失败")
    return failed


def _build_child_env(
    *,
    repo_root: Path,
    module: str,
    action: str,
    planned_os: str,
    assume_yes: bool,
    backup_run_id: str,
    deep: bool,
    color_always: bool,
    quiet_result: bool,
) -> dict[str, str]:
    env = dict(os.environ)
    env["DOTFILES_ROOT"] = str(repo_root)
    env["DOTF_MODULE"] = module
    env["DOTF_ACTION"] = action
    env["DOTF_OS"] = planned_os
    env["DOTF_RUN_ID"] = backup_run_id
    env["PYTHONUNBUFFERED"] = "1"
    src_dir = str(repo_root / "src")
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if src_dir not in parts:
        parts.insert(0, src_dir)
    env["PYTHONPATH"] = os.pathsep.join(parts)

    if assume_yes:
        env["DOTF_YES"] = "1"
        env["ASSUME_YES"] = "1"
    if deep:
        env["DOTF_DEEP"] = "1"
    if color_always:
        env["DOTF_COLOR"] = "always"
    if quiet_result:
        env["DOTF_QUIET_RESULT"] = "1"
    return env


def _run_bash_streaming(
    script: str,
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    sink: _ActionSink,
    active_proc_box: list[subprocess.Popen[str] | None],
) -> int:
    proc = subprocess.Popen(
        ["bash", "-c", script, "_", *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    active_proc_box[0] = proc
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            sink.feed_line(line)
        return proc.wait()
    finally:
        active_proc_box[0] = None
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _normalize_bash_outcome(
    module: str,
    action: str,
    rc: int,
    duration_ms: int,
    handler_result: summary.Outcome | None,
) -> summary.Outcome:
    if handler_result is not None:
        status = handler_result.status
        reason = handler_result.reason
        exit_code = handler_result.exit_code
    elif rc == 0:
        status = "changed"
        reason = "ok"
        exit_code = 0
    else:
        status = "failed"
        reason = f"exit {rc}"
        exit_code = rc

    if rc != 0 and status != "failed":
        status = "failed"
        reason = reason or f"handler exit {rc}"
        exit_code = rc
    if status == "failed" and exit_code == 0:
        exit_code = 1

    clean_reason = sanitize_for_terminal(reason).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return summary.Outcome(
        status=status,
        module=module,
        action=action,
        duration_ms=duration_ms,
        exit_code=exit_code,
        reason=clean_reason,
    )


def _record_module_fact(module: str, action: str, result: str) -> None:
    try:
        from dotf_tui.apply_state_hook import _compute_manifest_managed

        kwargs: dict[str, Any] = {}
        managed = _compute_manifest_managed(action, module)
        if managed is not None:
            kwargs["manifest_managed"] = managed
        modules_state.apply_result(module, action, result, **kwargs)
    except Exception:
        pass


def _confirm_on_tty(human_out: TextIO) -> bool | None:
    """Ask confirmation on /dev/tty.

    Returns True (confirmed), False (declined), or None (/dev/tty unavailable).
    """
    try:
        tty_in = open("/dev/tty", "r", encoding="utf-8")
        tty_out = open("/dev/tty", "w", encoding="utf-8", buffering=1)
    except OSError:
        return None
    try:
        tty_out.write("按计划执行? [y/N]: ")
        tty_out.flush()
        reply = tty_in.readline().strip()
    except (EOFError, OSError):
        reply = ""
    finally:
        tty_in.close()
        tty_out.close()
    if reply in ("y", "Y"):
        return True
    human_out.write("已取消\n")
    human_out.flush()
    return False


def _blocked_reason(
    module: str,
    failed_modules: set[str],
    dependencies_map: dict[str, tuple[str, ...]],
) -> str | None:
    if module in failed_modules:
        return "same-module-failed"
    if module not in dependencies_map:
        if plan_protocol.is_artifact_module(module):
            return None
        raise KeyError(module)
    for dep in dependencies_map[module]:
        if dep in failed_modules:
            return "dependency-failed"
    return None


def execute_plan(
    plan_source: Path | str | dict[str, Any],
    *,
    assume_yes: bool = False,
    dry_run: bool = False,
    json_out: bool = False,
    continue_on_error: bool = False,
    config_extra: tuple[str, ...] | list[str] = (),
    doctor_extra: tuple[str, ...] | list[str] = (),
    repo_root: Path | None = None,
) -> int:
    """Validate and execute a versioned plan document in-process."""
    root = (repo_root or Path(os.environ.get("DOTFILES_ROOT") or modules.ROOT)).resolve()
    human_out: TextIO = sys.stderr if json_out else sys.stdout
    status_mode = os.environ.get("DOTF_STATUS_MODE") == "1"
    verbose = os.environ.get("DOTF_VERBOSE") == "1"
    tty_human = (not json_out) and term.is_tty(sys.stdout)
    color_always = (
        tty_human
        and not os.environ.get("DOTF_COLOR")
        and not os.environ.get("NO_COLOR")
        and os.environ.get("TERM") != "dumb"
    )
    quiet_result = tty_human and (not verbose) and (not status_mode)
    progress_enabled = (not json_out) and (not verbose) and (not status_mode) and term.is_tty(sys.stderr)

    def action_quiet(act: str) -> bool:
        return progress_enabled and act != "doctor"

    # 1. Validate plan BEFORE any handler loads
    try:
        raw_doc = plan_source if isinstance(plan_source, dict) else plan_protocol.load(Path(plan_source))
        document = plan_protocol.validate(raw_doc, dry_run=dry_run)
    except (plan_protocol.ProtocolError, OSError, SystemExit) as exc:
        print(f"计划协议校验失败: {exc}", file=sys.stderr)
        return 2

    planned_os: str = document["planned_os"]
    profile: str = document["profile"] or ""
    actions: list[dict[str, Any]] = document["actions"]
    total_actions = len(actions)

    # Snapshot initial validated dependency metadata (never re-read registry mid-run).
    dependencies_map: dict[str, tuple[str, ...]] = {
        mod["name"]: plan_protocol.transitive_dependencies(document, mod["name"])
        for mod in document["modules"]
    }
    registry_list = modules.load_registry()
    registry_by_name: dict[str, dict[str, Any]] = {
        str(m["name"]): m for m in registry_list if isinstance(m, dict) and m.get("name")
    }
    handlers_dir = modules.effective_handlers_dir()

    prev_color = os.environ.get("DOTF_COLOR")
    if color_always:
        os.environ["DOTF_COLOR"] = "always"

    run_id = ""
    run_finalized = False
    active_proc_box: list[subprocess.Popen[str] | None] = [None]
    counts = {
        "changed": 0,
        "unchanged": 0,
        "skipped": 0,
        "failed": 0,
        "blocked": 0,
        "not-run": 0,
    }
    prev_sigint = None
    prev_sigterm = None
    installed_signals = False

    try:
        # 2. Render plan table
        if not status_mode:
            plan_actions = [
                planner.PlanAction(
                    module=item["module"],
                    action=item["action"],
                    reason=item["reason"],
                    index=item["index"],
                )
                for item in actions
            ]
            header_lines = planner.format_plan_header(planned_os, profile, total_actions)
            if plan_actions:
                header_lines.extend(planner.format_plan_table(plan_actions))
            else:
                header_lines.append("（空计划）")
            human_out.write("\n".join(header_lines) + "\n\n")
            human_out.flush()

        if total_actions == 0:
            return 0

        if dry_run:
            human_out.write("dry-run: 不执行任何动作\n")
            human_out.flush()
            return 0

        read_only_plan = all(item["action"] == "doctor" for item in actions)

        # 3. Interactive confirmation (only when mutating and not --yes)
        if not assume_yes and not status_mode and not read_only_plan:
            confirmed = _confirm_on_tty(human_out)
            if confirmed is None:
                print("错误: 非 TTY 环境请使用 --yes 或 --dry-run", file=sys.stderr)
                return 1
            if not confirmed:
                return 1

        # 4. Install signal handlers (main thread only)
        if threading.current_thread() is threading.main_thread():
            def _handle_signal(signum: int, _frame: Any) -> None:
                nonlocal run_finalized
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                proc = active_proc_box[0]
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                done = counts["changed"] + counts["unchanged"] + counts["skipped"] + counts["failed"]
                try:
                    sys.stderr.write(f"\r\033[K✗ 中断  已完成 {done}/{total_actions}\n")
                    sys.stderr.flush()
                except OSError:
                    pass
                if run_id and not run_finalized:
                    try:
                        execution_state.interrupt_run(run_id)
                    except Exception:
                        pass
                    run_finalized = True
                code = 130 if signum == signal.SIGINT else 143
                raise _InterruptedRun(code)

            prev_sigint = signal.getsignal(signal.SIGINT)
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGINT, _handle_signal)
            signal.signal(signal.SIGTERM, _handle_signal)
            installed_signals = True

        # 5. Create execution journal (skip for read-only status / pure doctor)
        if not status_mode and not read_only_plan:
            try:
                run_id, _ = execution_state.create_run(document)
            except (execution_state.StateError, OSError, ValueError) as exc:
                print(f"错误: {sanitize_for_terminal(str(exc))}", file=sys.stderr)
                return 2

        backup_run_id = os.environ.get("DOTF_RUN_ID") or run_id or backup.generate_run_id()
        home = os.environ.get("HOME", str(Path.home()))
        state_home = os.environ.get("XDG_STATE_HOME") or None
        deep_env = os.environ.get("DOTF_DEEP") == "1"
        color_enabled = term.color_mode(stream=human_out)

        failed = False
        failed_modules: set[str] = set()
        outcomes: list[summary.Outcome] = []

        def record_scheduled_state(state: str, index: int, module: str, action: str, reason: str) -> None:
            outcome = summary.Outcome(state, module, action, 0, 0, reason)
            outcomes.append(outcome)
            counts[state] += 1
            if not action_quiet(action) and not tty_human:
                human_out.write(f"RESULT\t{state}\t{module}\t{action}\t0\t0\t{reason}\n")
                human_out.flush()
            if run_id:
                execution_state.action_finish(
                    run_id,
                    index,
                    state,
                    result_status=state,
                    duration_ms=0,
                    exit_code=0,
                    reason=reason,
                )

        # 6. Main execution loop
        for pos, item in enumerate(actions):
            idx: int = item["index"]
            action: str = item["action"]
            module: str = item["module"]
            reason: str = item["reason"]

            if failed_modules:
                try:
                    why = _blocked_reason(module, failed_modules, dependencies_map)
                except KeyError:
                    print(f"错误: 已验证计划缺少模块依赖元数据: {module}", file=sys.stderr)
                    return 2
                if why is not None:
                    record_scheduled_state("blocked", idx, module, action, why)
                    continue

            if run_id:
                execution_state.action_start(run_id, idx)

            if not action_quiet(action):
                human_out.write(f"→ {action} {module} ({reason})\n")
                human_out.flush()

            extra: list[str] = []
            if action == "config" and module == "agents" and config_extra:
                extra = list(config_extra)
            elif action == "doctor" and module == "agents" and doctor_extra:
                extra = list(doctor_extra)
            elif action not in plan_protocol.ALL_ACTIONS:
                print(f"未知动作: {action}", file=sys.stderr)
                return 2

            sink = _ActionSink(
                human_out=human_out,
                progress_stream=sys.stderr,
                total_actions=total_actions,
                index=idx,
                module=module,
                action=action,
                quiet=action_quiet(action),
                drop_result=tty_human,
            )
            sink.start()
            t0 = time.monotonic()

            try:
                outcome = _dispatch_action(
                    action=action,
                    module=module,
                    extra=extra,
                    repo_root=root,
                    handlers_dir=handlers_dir,
                    mod_record=registry_by_name.get(module),
                    planned_os=planned_os,
                    assume_yes=assume_yes,
                    backup_run_id=backup_run_id,
                    home=home,
                    state_home=state_home,
                    deep_env=deep_env,
                    status_mode=status_mode,
                    color_always=color_always,
                    color_enabled=color_enabled,
                    quiet_result=quiet_result,
                    sink=sink,
                    active_proc_box=active_proc_box,
                    start_monotonic=t0,
                )
            except BaseException:
                sink.stop()
                raise

            counts[outcome.status] = counts.get(outcome.status, 0) + 1
            outcomes.append(outcome)
            sink.finish_outcome(outcome, quiet_result=quiet_result)

            action_failed = outcome.status == "failed" or outcome.exit_code != 0
            if action_failed:
                sink.replay_failure_tail(module, action)
                if run_id:
                    execution_state.action_finish(
                        run_id,
                        idx,
                        "failed",
                        result_status="failed",
                        duration_ms=outcome.duration_ms,
                        exit_code=outcome.exit_code or 1,
                        reason=outcome.reason or "handler failed",
                    )
            else:
                if run_id:
                    execution_state.action_finish(
                        run_id,
                        idx,
                        "completed",
                        result_status=outcome.status,
                        duration_ms=outcome.duration_ms,
                        exit_code=0,
                        reason=outcome.reason or outcome.status,
                    )

            if outcome.status in ("changed", "unchanged"):
                _record_module_fact(module, action, outcome.status)

            if action_failed:
                failed = True
                failed_modules.add(module)
                if continue_on_error:
                    print(f"动作失败；仅继续调度依赖无关动作: {module}/{action}", file=sys.stderr)
                    continue
                # Default fail-fast: classify remaining actions without loading them
                for pending in actions[pos + 1 :]:
                    p_idx = pending["index"]
                    p_action = pending["action"]
                    p_module = pending["module"]
                    try:
                        why = _blocked_reason(p_module, failed_modules, dependencies_map)
                    except KeyError:
                        print(f"错误: 已验证计划缺少模块依赖元数据: {p_module}", file=sys.stderr)
                        return 2
                    if why is not None:
                        record_scheduled_state("blocked", p_idx, p_module, p_action, why)
                    else:
                        record_scheduled_state("not-run", p_idx, p_module, p_action, "fail-fast")
                break

        # 7. Finalize journal, print summary, emit JSON
        if not status_mode:
            human_out.write("\n")
            human_out.flush()

        saved = ""
        if run_id:
            _, latest = execution_state.finalize_run(run_id, "failed" if failed else "completed")
            run_finalized = True
            saved = str(latest)

        if not status_mode:
            human_out.write(
                summary.render_summary(
                    outcomes,
                    total=total_actions,
                    report=saved,
                    enabled=term.color_mode(stream=human_out),
                )
                + "\n"
            )
            human_out.flush()

        if json_out:
            if run_id:
                payload = execution_state.build_json_payload(run_id)
            else:
                payload = sanitize_for_json(
                    {
                        "os": planned_os,
                        "profile": profile or None,
                        "summary": {
                            "changed": counts["changed"],
                            "unchanged": counts["unchanged"],
                            "skipped": counts["skipped"],
                            "failed": counts["failed"],
                            "blocked": counts["blocked"],
                            "not_run": counts["not-run"],
                        },
                        "actions": [
                            {
                                "status": o.status,
                                "module": o.module,
                                "action": o.action,
                                "duration_ms": o.duration_ms,
                                "exit_code": o.exit_code,
                                "reason_code": o.status,
                                "message": o.reason[:200],
                            }
                            for o in outcomes
                        ],
                    }
                )
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
            sys.stdout.flush()

        return 1 if failed else 0
    except _InterruptedRun as exc:
        return exc.exit_code
    finally:
        if installed_signals:
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
        if color_always:
            if prev_color is None:
                os.environ.pop("DOTF_COLOR", None)
            else:
                os.environ["DOTF_COLOR"] = prev_color


def _dispatch_action(
    *,
    action: str,
    module: str,
    extra: list[str],
    repo_root: Path,
    handlers_dir: Path,
    mod_record: dict[str, Any] | None,
    planned_os: str,
    assume_yes: bool,
    backup_run_id: str,
    home: str,
    state_home: str | None,
    deep_env: bool,
    status_mode: bool,
    color_always: bool,
    color_enabled: bool,
    quiet_result: bool,
    sink: _ActionSink,
    active_proc_box: list[subprocess.Popen[str] | None],
    start_monotonic: float,
) -> summary.Outcome:
    def elapsed_ms() -> int:
        return max(0, int((time.monotonic() - start_monotonic) * 1000))

    # 1. doctor: in-process L0 + optional bash L1 (--deep and not status mode)
    if action == "doctor":
        deep = deep_env or ("--deep" in extra)
        l1_extra = [a for a in extra if a != "--deep"]
        l1_handler = handlers_dir / module / "doctor.sh"

        _run_doctor_l0(module, mod_record, sink, home=home, color_enabled=color_enabled)

        if deep and not status_mode:
            if l1_handler.is_file():
                _mark_loaded(module, "doctor", str(l1_handler))
                sink.feed_line(f"doctor ({module}) — L1")
                env = _build_child_env(
                    repo_root=repo_root,
                    module=module,
                    action="doctor",
                    planned_os=planned_os,
                    assume_yes=assume_yes,
                    backup_run_id=backup_run_id,
                    deep=True,
                    color_always=color_always,
                    quiet_result=quiet_result,
                )
                l1_script = (
                    'set +e\n'
                    'DOTF_OS="$1"; export DOTF_OS; readonly DOTF_OS; shift\n'
                    'l1="$1"; shift\n'
                    'source "$DOTFILES_ROOT/scripts/lib/registry.sh"\n'
                    'source "$DOTFILES_ROOT/scripts/lib/config_safe.sh"\n'
                    'source "$DOTFILES_ROOT/scripts/lib/doctor_l0.sh"\n'
                    'source "$l1" "$@"\n'
                    'exit $?\n'
                )
                rc_l1 = _run_bash_streaming(
                    l1_script,
                    [planned_os, str(l1_handler), *l1_extra],
                    env=env,
                    cwd=repo_root,
                    sink=sink,
                    active_proc_box=active_proc_box,
                )
                if rc_l1 != 0:
                    sink.feed_line(f"fail  L1: exit {rc_l1}")
            else:
                sink.feed_line(f"skip  L1: 无约定式处理器 scripts/modules/{module}/doctor.sh")
        elif deep and status_mode:
            sink.feed_line("skip  L1: status 模式仅运行只读 L0")

        st, rsn, code = _map_doctor_status(sink.captured_lines)
        return summary.Outcome(st, module, action, elapsed_ms(), code, rsn)

    # 2. Explicit shell handler (<handlers_dir>/<module>/<action>.sh)
    handler = handlers_dir / module / f"{action}.sh"
    if handler.is_file():
        _mark_loaded(module, action, str(handler))
        env = _build_child_env(
            repo_root=repo_root,
            module=module,
            action=action,
            planned_os=planned_os,
            assume_yes=assume_yes,
            backup_run_id=backup_run_id,
            deep=deep_env,
            color_always=color_always,
            quiet_result=quiet_result,
        )
        bash_script = (
            'set -euo pipefail\n'
            'DOTF_OS="$1"; export DOTF_OS; readonly DOTF_OS; shift\n'
            'handler="$1"; shift\n'
            'source "$DOTFILES_ROOT/scripts/lib/result.sh"\n'
            'source "$handler" "$@"\n'
        )
        rc = _run_bash_streaming(
            bash_script,
            [planned_os, str(handler), *extra],
            env=env,
            cwd=repo_root,
            sink=sink,
            active_proc_box=active_proc_box,
        )
        return _normalize_bash_outcome(module, action, rc, elapsed_ms(), sink.handler_result)

    # 3. Generic deconfig (in-process)
    if action == "deconfig":
        _mark_loaded(module, "deconfig", "registry")
        try:
            config_deploy._load_registry_module(repo_root, module)
            res = config_deploy.deconfig_owned(
                module,
                repo_root=repo_root,
                home=home,
                state_home=state_home,
                run_id=backup_run_id,
            )
        except (config_deploy.ConfigDeployError, SchemaError, OSError, ValueError) as exc:
            msg = sanitize_for_terminal(str(exc)).replace("\t", " ").replace("\n", " ")
            sink.feed_line(f"config deploy failed: {msg}")
            return summary.Outcome("failed", module, action, elapsed_ms(), 1, msg)

        if res.status == "changed":
            return summary.Outcome("changed", module, action, elapsed_ms(), 0, "deconfigured owned targets")
        if res.status == "unchanged":
            return summary.Outcome("unchanged", module, action, elapsed_ms(), 0, "no owned unmodified targets")
        sink.feed_line(res.status)
        return summary.Outcome("failed", module, action, elapsed_ms(), 1, res.status)

    # 4. Agent skill desired ops (in-process)
    if action.startswith("skill."):
        _mark_loaded(module, action, "agents")
        from agents import desired_ops

        writer = _LineWriter(sink.feed_line)
        saved_env = {k: os.environ.get(k) for k in ("DOTFILES_ROOT", "DOTF_MODULE", "DOTF_ACTION")}
        os.environ["DOTFILES_ROOT"] = str(repo_root)
        os.environ["DOTF_MODULE"] = module
        os.environ["DOTF_ACTION"] = action
        try:
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                rc = desired_ops.run_desired_op(action, module, root=repo_root)
            writer.flush()
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return _normalize_bash_outcome(module, action, rc, elapsed_ms(), sink.handler_result)

    # 5. Generic registry config (in-process for copy/merge/render; bash fallback for symlink)
    if action == "config":
        _mark_loaded(module, "config", "registry")
        if mod_record is None or not modules.has_config(mod_record):
            return summary.Outcome("failed", module, action, elapsed_ms(), 1, f"{module} has no config capability")
        cfg = mod_record.get("config")
        strategy = str(cfg.get("strategy") or "") if isinstance(cfg, dict) else ""
        if not strategy:
            return summary.Outcome("failed", module, action, elapsed_ms(), 1, f"{module}: missing config.strategy")

        if strategy in {"copy", "merge", "render"}:
            sink.feed_line("PROGRESS\tdeploy\t0\t0")
            try:
                status, warnings = config_handler.run_config(
                    module,
                    repo_root=repo_root,
                    home=home,
                    state_home=state_home,
                    run_id=backup_run_id,
                )
            except (config_deploy.ConfigDeployError, SchemaError, OSError, ValueError) as exc:
                detail = sanitize_for_terminal(str(exc)).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
                reason = f"{module}: {detail}" if detail else f"{module}: safe {strategy} deployment failed"
                return summary.Outcome("failed", module, action, elapsed_ms(), 1, reason)

            for warning_line in warnings:
                sink.feed_line(warning_line)
            first_note = ""
            for warning_line in warnings:
                if warning_line.startswith("warning: "):
                    first_note = " · " + warning_line[len("warning: ") :]
                    break
            if status == "unchanged":
                return summary.Outcome("unchanged", module, action, elapsed_ms(), 0, f"{module} already deployed{first_note}")
            return summary.Outcome("changed", module, action, elapsed_ms(), 0, f"{module} deployed{first_note}")

        if strategy == "symlink":
            env = _build_child_env(
                repo_root=repo_root,
                module=module,
                action="config",
                planned_os=planned_os,
                assume_yes=assume_yes,
                backup_run_id=backup_run_id,
                deep=deep_env,
                color_always=color_always,
                quiet_result=quiet_result,
            )
            symlink_script = (
                'set -euo pipefail\n'
                'DOTF_OS="$1"; export DOTF_OS; readonly DOTF_OS; shift\n'
                'source "$DOTFILES_ROOT/scripts/lib/result.sh"\n'
                'source "$DOTFILES_ROOT/scripts/lib/handler_common.sh"\n'
                'dotf_handler_init\n'
                'dotf_registry_config "$DOTF_MODULE" "$@"\n'
            )
            rc = _run_bash_streaming(
                symlink_script,
                [planned_os, *extra],
                env=env,
                cwd=repo_root,
                sink=sink,
                active_proc_box=active_proc_box,
            )
            return _normalize_bash_outcome(module, action, rc, elapsed_ms(), sink.handler_result)

        return summary.Outcome(
            "failed", module, action, elapsed_ms(), 1, f"{module}: unsupported config strategy {strategy}"
        )

    # 6. Missing handler: fail closed (compat_adapter.sh retired)
    reason = f"缺少处理器 {handlers_dir / module / f'{action}.sh'}"
    return summary.Outcome("failed", module, action, elapsed_ms(), 1, reason)


def run_single_action(
    action: str,
    module: str,
    *,
    extra: tuple[str, ...] | list[str] = (),
    repo_root: Path | None = None,
    assume_yes: bool = False,
) -> int:
    """Execute one action through the production dispatcher (for internal/test callers)."""
    root = (repo_root or Path(os.environ.get("DOTFILES_ROOT") or modules.ROOT)).resolve()
    registry_list = modules.load_registry()
    mod_record = next(
        (m for m in registry_list if isinstance(m, dict) and m.get("name") == module),
        None,
    )
    handlers_dir = modules.effective_handlers_dir()
    planned_os = modules.detect_os()
    home = os.environ.get("HOME", str(Path.home()))
    state_home = os.environ.get("XDG_STATE_HOME") or None
    backup_run_id = os.environ.get("DOTF_RUN_ID") or backup.generate_run_id()
    deep_env = os.environ.get("DOTF_DEEP") == "1"
    status_mode = os.environ.get("DOTF_STATUS_MODE") == "1"
    active_proc_box: list[subprocess.Popen[str] | None] = [None]

    sink = _ActionSink(
        human_out=sys.stdout,
        progress_stream=sys.stderr,
        total_actions=1,
        index=1,
        module=module,
        action=action,
        quiet=False,
        drop_result=False,
        animate=False,
    )
    sink.start()
    try:
        outcome = _dispatch_action(
            action=action,
            module=module,
            extra=list(extra),
            repo_root=root,
            handlers_dir=handlers_dir,
            mod_record=mod_record,
            planned_os=planned_os,
            assume_yes=assume_yes,
            backup_run_id=backup_run_id,
            home=home,
            state_home=state_home,
            deep_env=deep_env,
            status_mode=status_mode,
            color_always=False,
            color_enabled=term.color_mode(stream=sys.stdout),
            quiet_result=False,
            sink=sink,
            active_proc_box=active_proc_box,
            start_monotonic=time.monotonic(),
        )
    except BaseException:
        sink.stop()
        raise
    sink.finish_outcome(outcome, quiet_result=False)
    if outcome.status == "failed" or outcome.exit_code != 0:
        return outcome.exit_code or 1
    return 0


_USAGE = "用法: run_plan.sh [--yes] [--dry-run] [--json] [--continue-on-error] --plan-file <path>"


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    assume_yes = False
    dry_run = False
    json_out = False
    continue_on_error = False
    plan_file = ""
    config_extra: list[str] = []
    doctor_extra: list[str] = []

    i = 0
    while i < len(raw_argv):
        arg = raw_argv[i]
        if arg == "--yes":
            assume_yes = True
        elif arg == "--dry-run":
            dry_run = True
        elif arg == "--json":
            json_out = True
        elif arg == "--continue-on-error":
            continue_on_error = True
        elif arg == "--plan-file":
            i += 1
            plan_file = raw_argv[i] if i < len(raw_argv) else ""
        elif arg == "--config-extra":
            i += 1
            config_extra.append(raw_argv[i] if i < len(raw_argv) else "")
        elif arg == "--doctor-extra":
            i += 1
            doctor_extra.append(raw_argv[i] if i < len(raw_argv) else "")
        elif arg in ("-h", "--help"):
            print(_USAGE)
            return 0
        else:
            print(f"run_plan: 未知选项 {arg}", file=sys.stderr)
            return 2
        i += 1

    if not plan_file or not Path(plan_file).is_file():
        print("错误: 需要有效的 --plan-file", file=sys.stderr)
        return 2
    return execute_plan(
        Path(plan_file),
        assume_yes=assume_yes,
        dry_run=dry_run,
        json_out=json_out,
        continue_on_error=continue_on_error,
        config_extra=config_extra,
        doctor_extra=doctor_extra,
    )


if __name__ == "__main__":
    raise SystemExit(main())
