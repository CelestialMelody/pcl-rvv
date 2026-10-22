#!/usr/bin/env python3
"""检查板卡配置、SSH agent 和非交互连接，不泄露私有连接值。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
from typing import Sequence

from runner.exit_status import EXIT_STATUSES, machine_error


def is_socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(Path(path).stat().st_mode)
    except OSError:
        return False


def _agent_environment() -> dict[str, str]:
    environment = dict(os.environ)
    configured = environment.get("SSH_AUTH_SOCK")
    if configured and is_socket(configured):
        return environment
    probe = subprocess.run(
        ["systemctl", "--user", "show-environment"], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if probe.returncode == 0:
        for line in probe.stdout.splitlines():
            if line.startswith("SSH_AUTH_SOCK="):
                candidate = line.partition("=")[2]
                if candidate and is_socket(candidate):
                    environment["SSH_AUTH_SOCK"] = candidate
                    return environment
    raise ValueError("SSH agent is unavailable in the shell and user systemd environment")


def run_preflight(*, user: str, host: str, deployment_path: str,
                  ssh_command: Sequence[str],
                  require_existing: bool = False,
                  require_absent: bool = False) -> dict[str, object]:
    if not user or not host or not deployment_path or not Path(deployment_path).is_absolute():
        raise ValueError("board user, host, and an absolute deployment path are required")
    if require_existing and require_absent:
        raise ValueError("deployment path cannot be required both existing and absent")
    environment = _agent_environment()
    if require_existing:
        remote_probe = f"test -d {shlex.quote(deployment_path)}"
    elif require_absent:
        remote_probe = f"test ! -e {shlex.quote(deployment_path)}"
    else:
        remote_probe = "true"
    completed = subprocess.run(
        [*ssh_command, f"{user}@{host}", remote_probe], env=environment, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if completed.returncode:
        # ssh itself uses 255; any other status came from the remote probe, which
        # means the connection worked and the path check did not. Reporting both as
        # "connectivity failed" sends the reader to the wrong problem.
        if completed.returncode == 255:
            detail = completed.stderr.strip().splitlines()[-1:] or [""]
            return machine_error(
                "external_command_failure",
                "non-interactive SSH connectivity failed: " + (detail[0] or "see ssh output"),
                cause_exit_code=completed.returncode)
        expectation = ("does not exist" if require_existing
                       else "already exists" if require_absent else "check failed")
        return machine_error(
            "contract_error",
            f"remote deployment path {deployment_path} {expectation} "
            f"(remote status {completed.returncode}); run board_run_fresh to create it, "
            f"or pass the exact existing BOARD_DEPLOYMENT_ID")
    return {
        "status": "ok", "exit_code": EXIT_STATUSES["success"],
        "checks": ["configuration", "ssh_agent", "ssh_connectivity"],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--deployment-path", required=True)
    parser.add_argument("--ssh-command", default="ssh")
    parser.add_argument("--require-existing", action="store_true")
    parser.add_argument("--require-absent", action="store_true")
    args = parser.parse_args(argv)
    try:
        payload = run_preflight(
            user=args.user, host=args.host, deployment_path=args.deployment_path,
            ssh_command=shlex.split(args.ssh_command),
            require_existing=args.require_existing,
            require_absent=args.require_absent)
    except (OSError, ValueError) as error:
        payload = machine_error("preflight_error", str(error))
    if payload["status"] == "ok":
        from runner.console_output import emit_success
        emit_success(payload, human_message="board preflight passed")
    else:
        from runner.console_output import emit_error
        emit_error(payload)
    return int(payload["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
