#!/usr/bin/env python3
"""Run one command with compact progress while preserving its full output."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from runner.console_output import emit_step
from runner.exit_status import machine_error
from scripts.build_support import (
    BuildContractError, ExternalCommandError, run,
)


def _make_dry_run() -> bool:
    flags = os.environ.get("MAKEFLAGS", "").split()
    short_flags = flags[0] if flags and not flags[0].startswith("-") else ""
    return ("n" in short_flags or "--just-print" in flags or
            "--dry-run" in flags or "--recon" in flags)


def _verbose() -> bool:
    for name in ("PCL_E2E_VERBOSE", "VERBOSE"):
        if os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}:
            return True
    return False


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return str(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    parser.add_argument("--phase", default="step",
                        help="status-line phase: deploy, run, fetch, build, test, ...")
    parser.add_argument("--activity", default="Running")
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--success-message")
    parser.add_argument("--no-record-command", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    if _make_dry_run():
        return subprocess.run(command, check=False).returncode
    try:
        if args.log.exists() or args.log.is_symlink():
            raise BuildContractError(
                f"refusing to overwrite existing command log: {args.log}")
        args.log.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.log.with_name(f".{args.log.name}.tmp-{uuid.uuid4().hex}")
        completed = None
        command_error = None
        try:
            completed = run(
                command, log=temporary, progress_label=args.label,
                progress_activity=args.activity, progress_phase=args.phase)
        except ExternalCommandError as error:
            command_error = error
        output = temporary.read_text(encoding="utf-8") if temporary.exists() else ""
        prefix = "" if args.no_record_command else f"$ {shlex.join(command)}\n"
        with args.log.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(prefix)
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.unlink(missing_ok=True)
        if command_error is not None:
            raise ExternalCommandError(
                f"command failed; diagnostics in {args.log}",
                cause_exit_code=command_error.cause_exit_code)
        assert completed is not None
        # One line per step. On a terminal the progress display already closed with
        # `[OK] <phase> <label> (mm:ss)`, so printing again would duplicate it; a
        # redirected stream has no display line, so it gets the status line instead.
        from runner.console_output import progress_enabled
        if not progress_enabled(sys.stderr):
            emit_step("[OK]", args.phase, args.success_message or args.label,
                      detail=_display_path(args.log) if _verbose() else None)
        return 0
    except ExternalCommandError as error:
        payload = machine_error(
            "external_command_failure", str(error),
            cause_exit_code=error.cause_exit_code)
        from runner.console_output import emit_error
        emit_error(payload)
    except (BuildContractError, OSError, ValueError) as error:
        payload = machine_error("contract_error", str(error))
        from runner.console_output import emit_error
        emit_error(payload)
    return int(payload["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
