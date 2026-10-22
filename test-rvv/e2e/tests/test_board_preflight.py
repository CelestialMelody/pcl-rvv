"""板卡 preflight（运行前检查）与高层 Make 编排合同。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]


class BoardPreflightContracts(unittest.TestCase):
    def test_existing_deployment_probe_is_busybox_compatible(self) -> None:
        from scripts import board_preflight

        commands: list[list[str]] = []

        def fake_run(command, **_kwargs):
            commands.append(list(command))
            if command[:3] == ["systemctl", "--user", "show-environment"]:
                return subprocess.CompletedProcess(
                    command, 0,
                    stdout="SSH_AUTH_SOCK=/run/user/1000/agent.sock\n", stderr="")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(board_preflight, "is_socket", return_value=True), \
                mock.patch.object(board_preflight.subprocess, "run", side_effect=fake_run):
            result = board_preflight.run_preflight(
                user="u", host="h", deployment_path="/remote/path with space",
                ssh_command=["ssh"], require_existing=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(commands[-1][-1], "test -d '/remote/path with space'")
        self.assertNotIn("test -d --", commands[-1][-1])

    def test_systemd_agent_is_injected_only_into_probe_environment(self) -> None:
        from scripts import board_preflight

        calls: list[tuple[list[str], dict[str, str]]] = []

        def fake_run(command, **kwargs):
            environment = dict(kwargs.get("env") or {})
            calls.append((list(command), environment))
            if command[:3] == ["systemctl", "--user", "show-environment"]:
                return subprocess.CompletedProcess(
                    command, 0,
                    stdout="SSH_AUTH_SOCK=/run/user/1000/ssh-agent.socket\n", stderr="")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        original_agent = os.environ.get("SSH_AUTH_SOCK")
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(board_preflight.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(board_preflight, "is_socket", return_value=True):
            result = board_preflight.run_preflight(
                user="board-user", host="board-host", deployment_path="/remote/exact",
                ssh_command=["ssh", "-o", "BatchMode=yes"],
            )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(os.environ.get("SSH_AUTH_SOCK"), original_agent)
        self.assertIn("SSH_AUTH_SOCK", calls[-1][1])
        self.assertNotIn("/run/user", json.dumps(result))
        self.assertNotIn("board-user", json.dumps(result))
        self.assertNotIn("board-host", json.dumps(result))

    def test_make_dry_runs_expose_complete_high_level_chains(self) -> None:
        variables = (
            "APP_ID=lidar_ground_cluster",
            "PCL_RVV_BOARD_USER=<ssh-user>",
            "PCL_RVV_BOARD_HOST=<board-host>",
            "PCL_RVV_BOARD_REMOTE_PATH=<remote-path>",
            "BOARD_EXISTING_DEPLOYMENT_PATH=<existing-deployment>",
            "BOARD_COLLECTION_ID=fixture-run",
        )
        for target in ("build_baseline", "qemu_smoke", "board_run", "board_run_fresh"):
            with self.subTest(target=target):
                result = subprocess.run(
                    ["make", "--no-print-directory", "-n", target, *variables],
                    cwd=ROOT, text=True, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                if target == "build_baseline":
                    self.assertIn("build_layers.py", result.stdout)
                elif target == "qemu_smoke":
                    self.assertIn("build_profile.py qemu-smoke", result.stdout)
                elif target == "board_run_fresh":
                    self.assertIn("run_board_quick", result.stdout)
                    self.assertIn("runner.correctness board-collection", result.stdout)
                else:
                    self.assertIn("run_board_quick", result.stdout)
        board = subprocess.run(
            ["make", "--no-print-directory", "-n", "board_run", *variables],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertIn("<existing-deployment>", board.stdout)
        self.assertNotIn("mkdir -p '<existing-deployment>'", board.stdout)
    def test_a_missing_remote_path_is_not_reported_as_connectivity(self) -> None:
        """远端 test -d 失败说明路径不在，不是连不上。"""

        from scripts import board_preflight

        def fake_run(command, **_kwargs):
            if command[:3] == ["systemctl", "--user", "show-environment"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/run/agent.sock"}, clear=True), \
                mock.patch.object(board_preflight, "is_socket", return_value=True), \
                mock.patch.object(board_preflight.subprocess, "run", side_effect=fake_run):
            result = board_preflight.run_preflight(
                user="u", host="h", deployment_path="/remote/missing",
                ssh_command=["ssh"], require_existing=True)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["category"], "contract_error")
        self.assertIn("does not exist", result["message"])
        self.assertIn("board_run_fresh", result["message"])
        self.assertNotIn("connectivity", result["message"])

    def test_ssh_255_is_reported_as_connectivity(self) -> None:
        from scripts import board_preflight

        def fake_run(command, **_kwargs):
            if command[:3] == ["systemctl", "--user", "show-environment"]:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                command, 255, stdout="",
                stderr="ssh: connect to host h port 22: Connection timed out\n")

        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/run/agent.sock"}, clear=True), \
                mock.patch.object(board_preflight, "is_socket", return_value=True), \
                mock.patch.object(board_preflight.subprocess, "run", side_effect=fake_run):
            result = board_preflight.run_preflight(
                user="u", host="h", deployment_path="/remote/x",
                ssh_command=["ssh"], require_existing=True)
        self.assertEqual(result["category"], "external_command_failure")
        self.assertIn("connectivity", result["message"])
        self.assertIn("Connection timed out", result["message"])

    def test_clean_runs_and_board_clean_preview_without_deleting(self) -> None:
        """重跑所需的清理可预览，且不会越界。"""

        runs = subprocess.run(
            ["make", "--no-print-directory", "-n", "clean-runs"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(runs.returncode, 0, runs.stderr)
        for expected in ("build/apps", "build/board-deploy", "tmp/e2e/runs",
                         "log/board", "log/board-workflow"):
            self.assertIn(expected, runs.stdout)
        # The PCL profile install is expensive and must survive.
        self.assertNotIn("build/profiles", runs.stdout)

        dry = subprocess.run(
            ["make", "--no-print-directory", "-n", "clean-runs", "DRY_RUN=1"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("would remove", dry.stdout)
        self.assertNotIn("rm -rf", dry.stdout)

    def test_clean_runs_refuses_an_absolute_override(self) -> None:
        completed = subprocess.run(
            ["make", "--no-print-directory", "clean-runs",
             "CLEAN_RUN_TARGETS=/etc"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("refusing unsafe path", completed.stdout + completed.stderr)

    def test_board_clean_refuses_paths_outside_the_remote_root(self) -> None:
        for override, message in (
                ("", "PCL_RVV_BOARD_REMOTE_PATH is required"),
                ("relative/path", "must be absolute")):
            with self.subTest(override=override):
                completed = subprocess.run(
                    ["make", "--no-print-directory", "board_clean",
                     "APP_ID=lidar_ground_cluster", "BOARD_COLLECTION_ID=x",
                     f"PCL_RVV_BOARD_REMOTE_PATH={override}"],
                    cwd=ROOT, capture_output=True, text=True, check=False)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(message, completed.stdout + completed.stderr)

        escaped = subprocess.run(
            ["make", "--no-print-directory", "board_clean",
             "APP_ID=lidar_ground_cluster", "BOARD_COLLECTION_ID=x",
             "BOARD_REMOTE_DEPLOYMENT_PATH=/etc/passwd"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertNotEqual(escaped.returncode, 0)
        self.assertIn("outside", escaped.stdout + escaped.stderr)


if __name__ == "__main__":
    unittest.main()
