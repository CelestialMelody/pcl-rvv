"""通用 correctness consumer。

共享层只负责 JSONL 生命周期、身份配对、错误出口和 adapter comparator 调度。
本模块不解释任何应用算法字段。
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Iterable, Mapping

import yaml

from .app_registry import FrameIdentity, RuntimeAdapter, load_runtime_adapter

_DEFAULT_BASELINE_RUN_ID = "baseline"
_DEFAULT_CANDIDATE_RUN_ID = "candidate"
_DEFAULT_CASE = "correctness"
E2E_ROOT = Path(__file__).resolve().parents[1]


class RecordLoadError(ValueError):
    def __init__(self, message: str, *, side: str, path: Path,
                 line: int | None = None,
                 identity: tuple[str, str] | None = None) -> None:
        super().__init__(message)
        self.side, self.path, self.line, self.identity = side, path, line, identity


class PairingError(ValueError):
    def __init__(self, missing_in_baseline: set[tuple[str, str]],
                 missing_in_candidate: set[tuple[str, str]]) -> None:
        super().__init__("baseline and candidate frame identity sets differ")
        self.missing_in_baseline = missing_in_baseline
        self.missing_in_candidate = missing_in_candidate


class EmptyInputError(ValueError):
    pass


class InvocationError(ValueError):
    pass


class StructuredArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise InvocationError(message)


def _load_jsonl(path: Path, *, side: str, allow_empty: bool) -> list[bytes]:
    """按二进制行读取，只检查记录边界；严格 JSON 合同由应用解析器负责。"""

    try:
        with path.open("rb") as stream:
            lines = list(stream)
    except OSError as error:
        raise RecordLoadError(str(error), side=side, path=path) from error
    for line_number, line in enumerate(lines, 1):
        if not line.endswith(b"\n") or not line.strip():
            raise RecordLoadError("each JSONL record must be non-empty and newline terminated",
                                  side=side, path=path, line=line_number)
    if not lines and not allow_empty:
        raise RecordLoadError("correctness JSONL is empty", side=side, path=path)
    return lines


def load_adapter_outputs(
    path: Path, *, adapter: RuntimeAdapter, app_id: str, case: str,
    mode: str, run_id: str, side: str = "input", allow_empty: bool = False,
) -> tuple[Any, ...]:
    """提取配对身份，将原始 JSONL 行交给应用适配器的解析器。

    最小解析只用于构造 FrameIdentity（帧身份）。临时文件必须保留原始字节，否则重新编码会
    擦除重复 key（对象键），使应用严格解析器无法发现输入问题。
    """

    outputs: list[Any] = []
    identities: set[tuple[str, str]] = set()
    lines = _load_jsonl(path, side=side, allow_empty=allow_empty)
    for line_number, line in enumerate(lines, 1):
        try:
            raw = json.loads(line.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("JSONL record must be an object")
        except ValueError as error:
            raise RecordLoadError(str(error), side=side, path=path,
                                  line=line_number) from error
        source = raw.get("source_sha256")
        dataset = raw.get("dataset_id")
        frame = raw.get("frame_pair_id") or raw.get("frame_id")
        if not all(isinstance(value, str) and value for value in (dataset, frame, source)):
            raise RecordLoadError("output record has incomplete identity", side=side,
                                  path=path, line=line_number)
        identity = FrameIdentity(app_id, dataset, frame, source, case, mode, run_id, side)
        key = (dataset, frame)
        try:
            with tempfile.NamedTemporaryFile(mode="wb", suffix=".jsonl") as stream:
                stream.write(line)
                stream.flush()
                parsed = adapter.parse_output(Path(stream.name), identity)
        except Exception as error:  # noqa: BLE001 - preserve side/line context
            raise RecordLoadError(str(error), side=side, path=path,
                                  line=line_number, identity=key) from error
        if key in identities:
            raise RecordLoadError(f"duplicate frame identity {key}", side=side, path=path,
                                  line=line_number, identity=key)
        identities.add(key)
        outputs.append(parsed)
    return tuple(outputs)


def check_quality_presence_contract(path: Path) -> None:
    """检查 GroundCluster C++ 合同生成的三条质量能力记录。

    `test_cpp` 已经在 QEMU 中运行 C++ 合同；这里复用正式 RuntimeAdapter 和 JSONL
    解析器验证序列化后的 semantic/instance truth presence（真值存在性）边界。
    """

    adapter = load_runtime_adapter(E2E_ROOT, "lidar_ground_cluster")
    outputs = load_adapter_outputs(
        path,
        adapter=adapter,
        app_id="lidar_ground_cluster",
        case="quality-presence",
        mode="synthetic_pcd",
        run_id="cpp-contract",
        side="input",
    )
    if len(outputs) != 3:
        raise ValueError("quality presence contract must contain exactly three records")
    records = [output.app_payload["ground_frame_record"] for output in outputs]
    semantic = [record.semantic_quality.truth_present for record in records]
    instance = [record.instance_quality.truth_present for record in records]
    statuses = [record.instance_quality.status for record in records]
    if semantic != [True, True, False]:
        raise ValueError(f"unexpected semantic truth presence sequence: {semantic!r}")
    if instance != [False, True, False]:
        raise ValueError(f"unexpected instance truth presence sequence: {instance!r}")
    if statuses[1] != "not_available":
        raise ValueError(
            "instance truth with no instances must serialize as not_available"
        )


def compare_adapter_outputs(
    baseline: Iterable[Any], candidate: Iterable[Any], *, adapter: RuntimeAdapter,
    thresholds: Mapping[str, Any],
) -> tuple[Any, ...]:
    left = {(item.envelope.identity.dataset_id, item.envelope.identity.frame_id): item
            for item in baseline}
    right = {(item.envelope.identity.dataset_id, item.envelope.identity.frame_id): item
             for item in candidate}
    if set(left) != set(right):
        raise PairingError(set(right) - set(left), set(left) - set(right))
    return tuple(adapter.compare_correctness(left[key], right[key], thresholds)
                 for key in sorted(left))


def _paired_records(baseline: Iterable[Any], candidate: Iterable[Any]):
    baseline_by_id = {(item.dataset_id, item.frame_id): item for item in baseline}
    candidate_by_id = {(item.dataset_id, item.frame_id): item for item in candidate}
    if set(baseline_by_id) != set(candidate_by_id):
        raise PairingError(set(candidate_by_id) - set(baseline_by_id),
                           set(baseline_by_id) - set(candidate_by_id))
    for identity in sorted(baseline_by_id):
        yield baseline_by_id[identity], candidate_by_id[identity]


def _read_tsv(path: Path, expected_header: tuple[str, ...], name: str) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            if tuple(reader.fieldnames or ()) != expected_header:
                raise ValueError(f"{name} header does not match the correctness contract")
            rows = [dict(row) for row in reader]
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise ValueError(f"cannot read {name}: {error}") from error
    if not rows:
        raise EmptyInputError(f"{name} has no rows")
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError(f"{name} contains a row with a missing or extra column")
    return rows


def _root_file(root: Path, relative: str, name: str) -> Path:
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or not relative:
        raise ValueError(f"{name} path must be relative to its root")
    path = root / candidate
    current = root
    for component in candidate.parts:
        current = current / component
        if current.is_symlink():
            raise ValueError(f"{name} path contains a symlink: {relative}")
    if not path.is_file():
        raise ValueError(f"{name} file is missing: {relative}")
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved_root not in resolved.parents:
        raise ValueError(f"{name} path escapes its root: {relative}")
    return resolved


def _argument_map(path: Path) -> dict[str, str]:
    data = path.read_bytes()
    if not data.endswith(b"\0"):
        raise ValueError(f"argument file is not NUL terminated: {path.name}")
    try:
        values = [item.decode("utf-8") for item in data[:-1].split(b"\0")]
    except UnicodeDecodeError as error:
        raise ValueError(f"argument file is not UTF-8: {path.name}") from error
    if values and not values[0].startswith("--"):
        values.pop(0)
    if len(values) % 2:
        raise ValueError(f"argument file has an unmatched option: {path.name}")
    result: dict[str, str] = {}
    for index in range(0, len(values), 2):
        option, value = values[index:index + 2]
        if not option.startswith("--") or not value:
            raise ValueError(f"argument file contains an invalid option/value pair: {path.name}")
        if option in result:
            raise ValueError(f"argument file repeats {option}: {path.name}")
        result[option] = value
    return result


def compare_board_collection(
    collection_root: Path, deployment_root: Path, app_id: str,
) -> tuple[int, Path, dict[str, Any]]:
    """按部署顺序和本次状态表比较已抓回的 board correctness collection。"""

    collection_root = Path(collection_root).resolve()
    deployment_root = Path(deployment_root).resolve()
    if not collection_root.is_dir() or not deployment_root.is_dir():
        raise ValueError("collection and deployment roots must be existing directories")
    order_header = (
        "dataset_id", "case", "frame_id", "pair_index", "sequence_index",
        "side", "run_id", "args_file",
    )
    status_header = (
        "dataset_id", "case", "frame_id", "side", "run_id", "exit_code",
        "cause_exit_code", "timed_out", "stdout_path", "stderr_path",
    )
    order_rows = _read_tsv(deployment_root / "order.tsv", order_header, "order.tsv")
    status_rows = _read_tsv(collection_root / "run-status.tsv", status_header,
                            "run-status.tsv")
    threshold_path = _root_file(deployment_root, "correctness-thresholds.yaml",
                                "correctness config")
    experiment = yaml.safe_load(threshold_path.read_text(encoding="utf-8"))
    if not isinstance(experiment, Mapping) or not isinstance(experiment.get("correctness"), Mapping):
        raise ValueError("correctness config must contain a correctness mapping")
    thresholds = experiment["correctness"]
    case_mode = experiment.get("mode")

    def key(row: Mapping[str, str]) -> tuple[str, str, str, str]:
        return row["dataset_id"], row["case"], row["frame_id"], row["side"]

    order_by_key: dict[tuple[str, str, str, str], dict[str, str]] = {}
    order_run_ids: set[str] = set()
    for row in order_rows:
        if row["pair_index"] != "0" or row["side"] not in {"baseline", "candidate"}:
            raise ValueError("correctness order must contain pair 0 for both sides only")
        identity = key(row)
        if identity in order_by_key or row["run_id"] in order_run_ids:
            raise ValueError("correctness order contains duplicate frame/side or run identity")
        if not row["args_file"]:
            raise ValueError("correctness order row has no args_file")
        order_by_key[identity] = row
        order_run_ids.add(row["run_id"])

    status_by_key: dict[tuple[str, str, str, str], dict[str, str]] = {}
    status_run_ids: set[str] = set()
    for row in status_rows:
        identity = key(row)
        if identity in status_by_key or row["run_id"] in status_run_ids:
            raise ValueError("run-status.tsv contains duplicate frame/side or run identity")
        if row["side"] not in {"baseline", "candidate"}:
            raise ValueError("run-status.tsv contains an invalid side")
        if row["exit_code"] not in {"0", "5"} or row["timed_out"] not in {"true", "false"}:
            raise ValueError("run-status.tsv contains an invalid exit or timeout value")
        cause = row["cause_exit_code"]
        if not cause or not cause.lstrip("-").isdigit():
            raise ValueError("run-status.tsv cause_exit_code must be an integer")
        if row["exit_code"] == "0" and (cause != "0" or row["timed_out"] != "false"):
            raise ValueError("successful run status must have zero cause and no timeout")
        if row["exit_code"] != "0" and cause == "0":
            raise ValueError("failed run status must retain a non-zero cause")
        status_by_key[identity] = row
        status_run_ids.add(row["run_id"])
    if set(order_by_key) != set(status_by_key):
        raise ValueError("order/status frame-side sets do not match")
    for identity, ordered in order_by_key.items():
        if status_by_key[identity]["run_id"] != ordered["run_id"]:
            raise ValueError("order/status run_id does not match for a frame side")
    for dataset_id, case_name, frame_id in dict.fromkeys(
            (row["dataset_id"], row["case"], row["frame_id"]) for row in order_rows):
        sides = {row["side"] for row in order_rows
                 if (row["dataset_id"], row["case"], row["frame_id"]) ==
                 (dataset_id, case_name, frame_id)}
        if sides != {"baseline", "candidate"}:
            raise ValueError("each correctness frame must have baseline and candidate rows")

    app_adapter = None
    reports: list[dict[str, Any]] = []
    any_execution_failure = False
    any_contract_failure = False
    first_cause: int | None = None
    frame_keys = list(dict.fromkeys((r["dataset_id"], r["case"], r["frame_id"])
                                    for r in order_rows))
    for dataset_id, case_name, order_frame_id in frame_keys:
        side_data: dict[str, dict[str, Any]] = {}
        execution_pass = True
        frame_cause: int | None = None
        for side in ("baseline", "candidate"):
            pair_key = (dataset_id, case_name, order_frame_id, side)
            ordered = order_by_key[pair_key]
            status = status_by_key[pair_key]
            args_path = _root_file(deployment_root, ordered["args_file"], "args")
            args = _argument_map(args_path)
            if args.get("--dataset-id") != dataset_id:
                raise ValueError(f"{side} args dataset_id does not match order.tsv")
            expected_source = args.get("--source-sha256")
            expected_frame_id = args.get("--frame-id") or args.get("--frame-pair-id")
            expected_mode = str(case_mode or args.get("--adapter") or "")
            if not expected_source or not expected_frame_id or not expected_mode:
                raise ValueError(f"{side} args do not carry frame, source, and mode identity")
            if expected_mode != (case_mode or args.get("--adapter")):
                raise ValueError(f"{side} args mode does not match correctness configuration")
            stdout_path = _root_file(collection_root, status["stdout_path"], "stdout")
            stderr_path = _root_file(collection_root, status["stderr_path"], "stderr")
            is_success = status["exit_code"] == "0" and status["cause_exit_code"] == "0" and status["timed_out"] == "false"
            execution_pass = execution_pass and is_success
            if not is_success:
                any_execution_failure = True
                if frame_cause is None:
                    frame_cause = int(status["cause_exit_code"])
                if first_cause is None:
                    first_cause = int(status["cause_exit_code"])
            side_data[side] = {
                "run_id": status["run_id"],
                "exit_code": int(status["exit_code"]),
                "cause_exit_code": int(status["cause_exit_code"]),
                "timed_out": status["timed_out"] == "true",
                "stdout_path": status["stdout_path"],
                "stderr_path": status["stderr_path"],
                "stdout": stdout_path,
                "stderr": stderr_path,
                "args": args,
                "expected_source": expected_source,
                "expected_frame_id": expected_frame_id,
                "expected_mode": expected_mode,
            }

        baseline_args = side_data["baseline"]["args"]
        candidate_args = side_data["candidate"]["args"]
        for field in ("expected_source", "expected_frame_id", "expected_mode"):
            if side_data["baseline"][field] != side_data["candidate"][field]:
                raise ValueError(f"baseline/candidate args disagree on {field}")
        if baseline_args.get("--dataset-id") != candidate_args.get("--dataset-id"):
            raise ValueError("baseline/candidate args disagree on dataset_id")

        parse_pass = False
        comparison = None
        failure = None
        if execution_pass:
            try:
                if app_adapter is None:
                    from .app_registry import load_runtime_adapter
                    app_adapter = load_runtime_adapter(E2E_ROOT, app_id)
                parsed_sides: dict[str, tuple[Any, ...]] = {}
                for side in ("baseline", "candidate"):
                    item = side_data[side]
                    parsed = load_adapter_outputs(
                        item["stdout"], adapter=app_adapter, app_id=app_id,
                        case=case_name, mode=item["expected_mode"],
                        run_id=item["run_id"], side=side)
                    if len(parsed) != 1:
                        raise ValueError(f"{side} stdout must contain exactly one record")
                    identity = parsed[0].envelope.identity
                    if (identity.dataset_id != dataset_id or
                            identity.frame_id != item["expected_frame_id"] or
                            identity.source_sha256 != item["expected_source"] or
                            identity.mode != item["expected_mode"] or
                            identity.case != case_name or identity.side != side or
                            identity.run_id != item["run_id"]):
                        raise ValueError(f"{side} output identity does not match order/args/status")
                    if parsed[0].envelope.timing_mode != "correctness" or parsed[0].envelope.status != "success":
                        raise ValueError(f"{side} output is not successful correctness JSONL")
                    parsed_sides[side] = parsed
                pair_reports = compare_adapter_outputs(
                    parsed_sides["baseline"], parsed_sides["candidate"],
                    adapter=app_adapter, thresholds=thresholds)
                if len(pair_reports) != 1:
                    raise ValueError("one order frame must produce exactly one comparison")
                comparison = pair_reports[0].to_dict()
                parse_pass = True
                correctness_pass = pair_reports[0].correctness_pass
                if not correctness_pass:
                    any_contract_failure = True
                    failure = {
                        "status": "error", "category": "contract_error", "exit_code": 2,
                        "cause_exit_code": None,
                        "message": "application correctness comparator rejected the frame",
                    }
            except Exception as error:  # noqa: BLE001 - report each frame's parse failure
                any_contract_failure = True
                correctness_pass = False
                failure = {
                    "status": "error", "category": "contract_error", "exit_code": 2,
                    "cause_exit_code": None, "message": str(error),
                }
        else:
            correctness_pass = False
            failure = {
                "status": "error", "category": "external_command_failure", "exit_code": 5,
                "cause_exit_code": frame_cause or 1,
                "message": "one or both board executions failed",
            }

        reports.append({
            "schema_version": 1, "app_id": app_id, "dataset_id": dataset_id,
            "case": case_name, "frame_id": order_frame_id,
            "mode": side_data["baseline"]["expected_mode"],
            "baseline": {key: value for key, value in side_data["baseline"].items()
                         if key not in {"stdout", "stderr", "args", "expected_source", "expected_frame_id", "expected_mode"}},
            "candidate": {key: value for key, value in side_data["candidate"].items()
                          if key not in {"stdout", "stderr", "args", "expected_source", "expected_frame_id", "expected_mode"}},
            "execution_pass": execution_pass, "parse_pass": parse_pass,
            "correctness_pass": correctness_pass, "comparison": comparison,
            "failure": failure,
        })

    report_path = collection_root / "correctness-report.jsonl"
    try:
        with report_path.open("x", encoding="utf-8", newline="\n") as stream:
            for report in reports:
                stream.write(json.dumps(report, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":"), allow_nan=False) + "\n")
    except FileExistsError as error:
        raise ValueError(f"correctness report exists; refusing overwrite: {report_path}") from error
    summary = {"report_path": str(report_path), "report_count": len(reports),
               "execution_pass": not any_execution_failure,
               "correctness_pass": all(report["correctness_pass"] for report in reports)}
    if any_execution_failure:
        return 5, report_path, {**summary, "cause_exit_code": first_cause or 1}
    if any_contract_failure:
        return 2, report_path, summary
    return 0, report_path, summary


def _board_collection_cli(argv: list[str]) -> int:
    parser = StructuredArgumentParser(
        description="Compare the executions in one fetched board correctness collection")
    parser.add_argument("--collection-root", type=Path, required=True)
    parser.add_argument("--deployment-root", type=Path, required=True)
    parser.add_argument("--app-id", required=True)
    try:
        arguments = parser.parse_args(argv)
        status, report_path, summary = compare_board_collection(
            arguments.collection_root, arguments.deployment_root, arguments.app_id)
    except InvocationError as error:
        payload = {"status": "error", "category": "contract_error", "exit_code": 2,
                   "cause_exit_code": None, "message": str(error)}
        from runner.console_output import emit_error
        emit_error(payload)
        return 2
    except (OSError, ValueError, KeyError, csv.Error, yaml.YAMLError) as error:
        payload = {"status": "error", "category": "contract_error", "exit_code": 2,
                   "cause_exit_code": None, "message": str(error)}
        from runner.console_output import emit_error
        emit_error(payload)
        return 2
    if status == 5:
        from .exit_status import machine_error
        payload = machine_error("external_command_failure", "board execution failed",
                                cause_exit_code=int(summary["cause_exit_code"]))
        payload.update({"report_path": str(report_path), "report_count": summary["report_count"]})
        from runner.console_output import emit_error
        emit_error(payload)
        return 5
    if status != 0:
        payload = {"status": "error", "category": "contract_error", "exit_code": 2,
                   "cause_exit_code": None,
                   "message": "one or more board correctness comparisons failed",
                   **summary}
        from runner.console_output import emit_error
        emit_error(payload)
        return 2
    # One status line instead of a JSON envelope: the frame counts are the result,
    # the report path is an artifact.
    from runner.console_output import display_path, emit_step
    emit_step("[OK]", "compare", arguments.app_id,
              detail=f"{summary['report_count']}/{summary['report_count']} frames passed; "
                     f"report={display_path(report_path)}")
    return 0


def _emit_cli_error(*, error: Exception, category: str, case: str,
                    baseline_run_id: str, candidate_run_id: str, side: str,
                    path: Any = None, line: int | None = None,
                    identity: tuple[str, str] | None = None,
                    missing_in_baseline: set[tuple[str, str]] | None = None,
                    missing_in_candidate: set[tuple[str, str]] | None = None) -> int:
    def identities(values: set[tuple[str, str]] | None) -> list[dict[str, str]]:
        return [{"dataset_id": dataset_id, "frame_id": frame_id}
                for dataset_id, frame_id in sorted(values or set())]
    print(json.dumps({
        "status": "error", "category": category, "case": case,
        "baseline_run_id": baseline_run_id, "candidate_run_id": candidate_run_id,
        "side": side, "path": path, "line": line,
        "frame_identity": None if identity is None else {
            "dataset_id": identity[0], "frame_id": identity[1]},
        "missing_in_baseline": identities(missing_in_baseline),
        "missing_in_candidate": identities(missing_in_candidate),
        "message": str(error),
    }, sort_keys=True, separators=(",", ":")), file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    arguments_list = list(sys.argv[1:] if argv is None else argv)
    if arguments_list and arguments_list[0] == "board-collection":
        return _board_collection_cli(arguments_list[1:])
    parser = StructuredArgumentParser(description="Compare two correctness JSONL files")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--thresholds", type=Path, required=True)
    parser.add_argument("--baseline-run-id", default=_DEFAULT_BASELINE_RUN_ID)
    parser.add_argument("--candidate-run-id", default=_DEFAULT_CANDIDATE_RUN_ID)
    parser.add_argument("--case", default=_DEFAULT_CASE)
    parser.add_argument("--app-id", default="lidar_ground_cluster")
    try:
        arguments = parser.parse_args(argv)
    except InvocationError as error:
        return _emit_cli_error(
            error=error, category="invocation", case=_DEFAULT_CASE,
            baseline_run_id=_DEFAULT_BASELINE_RUN_ID,
            candidate_run_id=_DEFAULT_CANDIDATE_RUN_ID, side="invocation")
    try:
        from .app_registry import load_runtime_adapter
        experiment = yaml.safe_load(arguments.thresholds.read_text(encoding="utf-8"))
        if not isinstance(experiment, Mapping):
            raise ValueError("correctness config must be an object")
        thresholds = experiment.get("correctness")
        if not isinstance(thresholds, Mapping):
            raise ValueError("correctness config must contain correctness thresholds")
        mode = str(experiment.get("mode") or "synthetic_pcd")
        adapter = load_runtime_adapter(Path(__file__).resolve().parents[1], arguments.app_id)
        baseline = load_adapter_outputs(
            arguments.baseline, adapter=adapter, app_id=arguments.app_id,
            case=arguments.case, mode=mode, run_id=arguments.baseline_run_id,
            side="baseline", allow_empty=True)
        candidate = load_adapter_outputs(
            arguments.candidate, adapter=adapter, app_id=arguments.app_id,
            case=arguments.case, mode=mode, run_id=arguments.candidate_run_id,
            side="candidate", allow_empty=True)
        reports = list(compare_adapter_outputs(
            baseline, candidate, adapter=adapter, thresholds=thresholds))
        if not reports:
            raise EmptyInputError("baseline and candidate correctness JSONL are both empty")
        for report in reports:
            print(json.dumps(report.to_dict(), sort_keys=True,
                             separators=(",", ":"), allow_nan=False))
        return 0 if all(report.eligible_for_performance for report in reports) else 2
    except (OSError, ValueError) as error:
        side = error.side if isinstance(error, RecordLoadError) else (
            "pairing" if isinstance(error, PairingError) else
            "both" if isinstance(error, EmptyInputError) else "config")
        path = line = identity = None
        missing_in_baseline: set[tuple[str, str]] = set()
        missing_in_candidate: set[tuple[str, str]] = set()
        category = "input_parse"
        if isinstance(error, RecordLoadError):
            path, line, identity = str(error.path), error.line, error.identity
        elif isinstance(error, PairingError):
            category, path = "pairing", {"baseline": str(arguments.baseline),
                                          "candidate": str(arguments.candidate)}
            missing_in_baseline, missing_in_candidate = (
                error.missing_in_baseline, error.missing_in_candidate)
        elif isinstance(error, EmptyInputError):
            category, path = "empty_input", {"baseline": str(arguments.baseline),
                                              "candidate": str(arguments.candidate)}
        else:
            path = str(arguments.thresholds)
        return _emit_cli_error(
            error=error, category=category, case=arguments.case,
            baseline_run_id=arguments.baseline_run_id,
            candidate_run_id=arguments.candidate_run_id, side=side, path=path,
            line=line, identity=identity,
            missing_in_baseline=missing_in_baseline,
            missing_in_candidate=missing_in_candidate)


if __name__ == "__main__":
    raise SystemExit(main())
