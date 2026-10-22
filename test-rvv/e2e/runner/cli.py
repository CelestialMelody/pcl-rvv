"""LiDAR 端到端执行器的机器可读命令行入口。

``run-one`` 保存单一构建的逐帧诊断记录；``compare`` 对两侧记录执行冻结的
严格正确性门禁。local（本机）和 QEMU（仿真器）都只提供正确性与
日志形状证据，因此输出始终禁止性能结论和 decision bucket（决策桶）。
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any, Mapping

from jsonschema.exceptions import SchemaError, ValidationError

from .config import resolve_experiment
from .app_registry import FrameIdentity, load_runtime_adapter
from .correctness import compare_adapter_outputs, load_adapter_outputs
from .execute import RunnerContractError, _atomic_write_new, resolve_binary, run_case
from .models import ResolvedConfig, RunMode, RunRecord, Thresholds

E2E_ROOT = Path(__file__).resolve().parents[1]


class InvocationError(ValueError):
    """命令行参数不满足公开入口合同。"""


class StructuredArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InvocationError(message)


def _json_line(payload: dict[str, Any], *, stream: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False), file=stream)


def _emit_error(category: str, error: Exception, command: str | None,
                details: Mapping[str, Any] | None = None,
                cause_exit_code: int | None = None) -> int:
    from .exit_status import EXIT_STATUSES

    if category in {"execution", "timeout"}:
        project_exit_code = EXIT_STATUSES["external_command_failure"]
        cause_exit_code = cause_exit_code if cause_exit_code is not None else 1
    elif category == "environment":
        project_exit_code = EXIT_STATUSES["preflight_error"]
        cause_exit_code = None
    else:
        project_exit_code = EXIT_STATUSES["contract_error"]
        cause_exit_code = None
    payload = {
        "schema_version": 1,
        "status": "error",
        "category": category,
        "command": command,
        "exit_code": project_exit_code,
        "cause_exit_code": cause_exit_code,
        "message": str(error),
    }
    if details is not None:
        payload["details"] = dict(details)
    _json_line(payload, stream=sys.stderr)
    return project_exit_code


def _common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--experiment", type=Path, required=True)
    parser.add_argument("--mode", choices=tuple(item.value for item in RunMode), required=True)
    parser.add_argument("--frames", type=int)
    parser.add_argument("--run-root", type=Path)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)


def _parser() -> StructuredArgumentParser:
    parser = StructuredArgumentParser(description="Run the LiDAR end-to-end correctness experiment")
    subparsers = parser.add_subparsers(dest="command", required=True)
    one = subparsers.add_parser("run-one")
    _common_arguments(one)
    one.add_argument("--build", type=Path, required=True)
    compare = subparsers.add_parser("compare")
    _common_arguments(compare)
    compare.add_argument("--baseline-build", type=Path, required=True)
    compare.add_argument("--candidate-build", type=Path, required=True)
    return parser


def _validate_invocation(arguments: argparse.Namespace) -> RunMode:
    mode = RunMode(arguments.mode)
    if arguments.frames is not None and (
        isinstance(arguments.frames, bool) or arguments.frames < 1
    ):
        raise InvocationError("--frames must be a positive integer")
    if mode is RunMode.QEMU and arguments.frames not in (None, 1):
        raise InvocationError("QEMU allows only --frames 1")
    if not math.isfinite(arguments.timeout_seconds) or arguments.timeout_seconds <= 0:
        raise InvocationError("--timeout-seconds must be positive")
    return mode


def _resolved(experiment: Path, build: Path, app_id: str | None = None) -> ResolvedConfig:
    return resolve_experiment(experiment, build, None, app_id=app_id)


def _run(resolved: ResolvedConfig, mode: RunMode,
         arguments: argparse.Namespace) -> RunRecord:
    binary = resolve_binary(resolved, app_id=arguments.app_id)
    return run_case(
        resolved,
        binary,
        mode,
        frame_limit=arguments.frames,
        run_root=arguments.run_root,
        timeout_seconds=arguments.timeout_seconds,
        app_id=arguments.app_id,
    )


def _run_failure(record: RunRecord) -> RunnerContractError | None:
    if record.success:
        return None
    category = record.failure_category or "execution"
    reason = record.failure_reason or "run record contains failed frames"
    return RunnerContractError(category, reason)


def _run_one(arguments: argparse.Namespace, mode: RunMode) -> int:
    resolved = _resolved(arguments.experiment, arguments.build, arguments.app_id)
    record = _run(resolved, mode, arguments)
    failure = _run_failure(record)
    if failure is not None:
        cause = next((frame.cause_exit_code for frame in record.frames
                      if frame.exit_code not in {None, 0}), None)
        return _emit_error(
            failure.category, failure, "run-one", cause_exit_code=cause)
    case = str(resolved.experiment["experiment_id"])
    for frame in record.frames:
        _strict_frame(frame, record, case, arguments.app_id)
    _json_line({
        "schema_version": 1,
        "status": "ok",
        "exit_code": 0,
        "command": "run-one",
        "app_id": arguments.app_id,
        "mode": mode.value,
        "evidence_role": record.evidence_role,
        "performance_conclusion_allowed": False,
        "decision_bucket": None,
        "decision_bucket_status": "not_applicable",
        "run": record.to_dict(),
    }, stream=sys.stdout)
    return 0


def _check_comparable(left: ResolvedConfig, right: ResolvedConfig) -> None:
    identities = (
        left.dataset.get("dataset_id"), left.input_manifest_sha256,
        left.experiment.get("experiment_id"),
    )
    other = (
        right.dataset.get("dataset_id"), right.input_manifest_sha256,
        right.experiment.get("experiment_id"),
    )
    if identities != other:
        raise RunnerContractError(
            "pairing", "baseline/candidate experiment, dataset, or input manifest mismatch"
        )


def _strict_frame(frame: Any, run: RunRecord, case: str, app_id: str) -> Any:
    if frame.parsed_json is None:
        raise RunnerContractError("parse", f"{frame.frame_id} has no parseable JSONL")
    try:
        import tempfile
        path = Path(tempfile.mktemp(prefix="pcl-cli-", suffix=".jsonl"))
        try:
            path.write_text(frame.stdout, encoding="utf-8")
            adapter = load_runtime_adapter(E2E_ROOT, app_id)
            mode = str(frame.parsed_json.get("mode") or
                       frame.parsed_json.get("adapter") or "runtime")
            loaded = load_adapter_outputs(
                path, adapter=adapter, app_id=app_id, case=case, mode=mode,
                run_id=run.run_id, side="input")
            if len(loaded) != 1:
                raise ValueError("frame output must contain exactly one record")
            return loaded[0]
        finally:
            path.unlink(missing_ok=True)
    except Exception as error:  # noqa: BLE001 - stable CLI parse category
        raise RunnerContractError("parse", f"{frame.frame_id}: {error}") from error


def _compare(arguments: argparse.Namespace, mode: RunMode) -> int:
    baseline_config = _resolved(arguments.experiment, arguments.baseline_build, arguments.app_id)
    candidate_config = _resolved(arguments.experiment, arguments.candidate_build, arguments.app_id)
    _check_comparable(baseline_config, candidate_config)
    baseline = _run(baseline_config, mode, arguments)
    candidate = _run(candidate_config, mode, arguments)
    for record in (baseline, candidate):
        failure = _run_failure(record)
        if failure is not None:
            cause = next((frame.cause_exit_code for frame in record.frames
                          if frame.exit_code not in {None, 0}), None)
            return _emit_error(
                failure.category, failure, "compare", cause_exit_code=cause)

    baseline_frames = {frame.frame_id: frame for frame in baseline.frames}
    candidate_frames = {frame.frame_id: frame for frame in candidate.frames}
    if set(baseline_frames) != set(candidate_frames):
        raise RunnerContractError("pairing", "baseline/candidate frame identity sets are inconsistent")
    thresholds = dict(baseline_config.experiment.get("correctness", {}))
    case = str(baseline_config.experiment["experiment_id"])
    adapter = load_runtime_adapter(E2E_ROOT, baseline_config.app_id)
    reports = []
    for frame_id in (frame.frame_id for frame in baseline.frames):
        baseline_execution = baseline_frames[frame_id]
        candidate_execution = candidate_frames[frame_id]
        import tempfile
        baseline_path = Path(tempfile.mktemp(prefix="pcl-baseline-", suffix=".jsonl"))
        candidate_path = Path(tempfile.mktemp(prefix="pcl-candidate-", suffix=".jsonl"))
        try:
            baseline_path.write_text(baseline_execution.stdout, encoding="utf-8")
            candidate_path.write_text(candidate_execution.stdout, encoding="utf-8")
            baseline_outputs = load_adapter_outputs(
                baseline_path, adapter=adapter, app_id=baseline_config.app_id,
                case=case, mode=str(baseline_config.experiment.get("mode") or
                                    baseline_config.dataset.get("adapter") or "runtime"),
                run_id=baseline.run_id, side="baseline")
            candidate_outputs = load_adapter_outputs(
                candidate_path, adapter=adapter, app_id=baseline_config.app_id,
                case=case, mode=str(baseline_config.experiment.get("mode") or
                                    baseline_config.dataset.get("adapter") or "runtime"),
                run_id=candidate.run_id, side="candidate")
            report = compare_adapter_outputs(
                baseline_outputs, candidate_outputs, adapter=adapter, thresholds=thresholds)[0]
        finally:
            baseline_path.unlink(missing_ok=True)
            candidate_path.unlink(missing_ok=True)
        reports.append(report)

    correctness_payload = {
        "schema_version": 1,
        "baseline_run_id": baseline.run_id,
        "candidate_run_id": candidate.run_id,
        "correctness_pass": all(report.correctness_pass for report in reports),
        "reports": [report.to_dict() for report in reports],
    }
    correctness_path = Path(candidate.run_directory) / "correctness-report.json"
    _atomic_write_new(correctness_path, correctness_payload)
    if not correctness_payload["correctness_pass"]:
        return _emit_error(
            "correctness", RunnerContractError("correctness", "at least one frame failed the correctness gate"),
            "compare", {
                "correctness_report": str(correctness_path),
                "reports": correctness_payload["reports"],
            },
        )
    evidence_role = "qemu_smoke_only" if mode is RunMode.QEMU else "local_diagnostic"
    _json_line({
        "schema_version": 1,
        "status": "ok",
        "exit_code": 0,
        "command": "compare",
        "app_id": arguments.app_id,
        "mode": mode.value,
        "evidence_role": evidence_role,
        "performance_conclusion_allowed": False,
        "decision_bucket": None,
        "decision_bucket_status": "not_applicable",
        "baseline_run": baseline.to_dict(),
        "candidate_run": candidate.to_dict(),
        "correctness": [report.to_dict() for report in reports],
    }, stream=sys.stdout)
    return 0


def main(argv: list[str] | None = None) -> int:
    command: str | None = None
    try:
        arguments = _parser().parse_args(argv)
        command = arguments.command
        mode = _validate_invocation(arguments)
        if command == "run-one":
            return _run_one(arguments, mode)
        return _compare(arguments, mode)
    except InvocationError as error:
        return _emit_error("invocation", error, command)
    except RunnerContractError as error:
        return _emit_error(error.category, error, command)
    except (KeyError, TypeError, ValueError) as error:
        return _emit_error("config", error, command)
    except (SchemaError, ValidationError) as error:
        return _emit_error("config", error, command)
    except RuntimeError as error:
        return _emit_error("execution", error, command)
    except (OSError, json.JSONDecodeError) as error:
        return _emit_error("execution", error, command)


if __name__ == "__main__":
    raise SystemExit(main())
