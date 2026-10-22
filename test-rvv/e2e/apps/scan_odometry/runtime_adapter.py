"""ScanOdometry 的共享 RuntimeAdapter。

本文件做什么：把 ScanOdometry 已有的 app-local 运行合同（``apps.scan_odometry.runtime`` 包）
转换为共享 ``runner.app_registry`` 定义的 RuntimeAdapter ABI（运行时适配器接口）。它只做
**输入/输出转换、异常包装和委托**，不复制位姿、ICP、收敛或计时业务逻辑——那些逻辑仍在
``runtime/`` 包的职责模块中。

导入约定：

- 本文件由共享 loader 用 ``importlib.util.spec_from_file_location`` 动态加载，应用目录**不在**
  ``sys.path`` 内，因此对 app-local runtime 只能使用**静态绝对导入**
  ``from apps.scan_odometry.runtime import ...``（E2E 根在 ``sys.path``）；
- 禁止修改 ``sys.path``，禁止 ``importlib`` / ``__import__`` 或任何动态 app-local import；
- 只用静态导入也使 loader 的「递归检查 app-local imports 且目标必须已声明」校验可执行。

共享 ABI 边界：本文件返回的 ``ParsedAppOutput.app_payload`` 只承载 ScanOdometry 自己的业务
字段；公共 envelope 只放跨应用执行、身份、状态和性能聚合所需字段。共享 dataclass 不新增任何
应用专属字段。

证据边界：本文件只证明 ABI 转换与委托；它不调用 PCL，不证明 RVV 路径命中，也不产生性能结论。
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Mapping

from runner.app_registry import (
    AdapterContractError,
    AdapterPreflightError,
    BoardInvocation,
    CommonFrameEnvelope,
    FrameIdentity,
    ParsedAppOutput,
    SchemaContract,
)
from runner.models import CorrectnessReport, GateResult

from apps.scan_odometry.runtime import config_schema, output_contract
from apps.scan_odometry.runtime.contract_primitives import APP_ROOT, fail, sha256_file

# ScanOdometry 的正式业务模式域。共享 ABI 只要求 `mode` 非空；本应用在这里自校自己的模式集合。
MODES = ("provided", "pcl_icp")
SCHEMA_ROOT = APP_ROOT / "config/schema"

# 共享 ABI 中由 ScanOdometry adapter 负责转换的业务字段集合。
#
# 5 个身份字段必须由应用从真实 frame manifest / 输入文件写入 output。adapter 只把它们
# 转换到共享 ABI，不从 ``identity.frame_id`` 推导 pair 成员，也不把缺失的 correspondence
# SHA 变成 ``None``。
_PAYLOAD_FIELDS = (
    "frame_pair_id", "sequence_index", "source_frame_id", "target_frame_id",
    "source_cloud_sha256", "target_cloud_sha256", "correspondence_sha256",
    "truth_present", "result_status", "correspondence_count", "iteration_count",
    "converged", "estimated_pose", "mean_squared_residual_m2", "rotation_error_rad",
    "translation_error_m", "eligible",
    "search_call_attempted", "call_attempted", "stage_ms", "registration_total_ms",
    "pcl_call_ms", "app_bookkeeping_ms",
)

def _resolved_mode(resolved: Any) -> str:
    """从 resolved config 读取应用业务模式并自校。"""

    experiment = getattr(resolved, "experiment", None)
    mode = experiment.get("mode") if isinstance(experiment, Mapping) else None
    if mode not in MODES:
        raise AdapterContractError(
            f"ScanOdometry experiment mode must be one of {', '.join(MODES)}, not {mode!r}")
    return mode


def _frame_field(frame: Mapping[str, Any], name: str) -> Any:
    if not isinstance(frame, Mapping) or name not in frame:
        raise AdapterPreflightError(f"ScanOdometry frame is missing {name!r}")
    return frame[name]


def schema_provider(config_type: str) -> SchemaContract:
    """返回 dataset/experiment 的 app-local schema 合同。"""

    if config_type not in {"dataset", "experiment"}:
        raise AdapterContractError(f"unknown ScanOdometry config type: {config_type!r}")
    path = SCHEMA_ROOT / f"{config_type}.schema.yaml"
    if not path.is_file():
        raise AdapterContractError(f"ScanOdometry app-local schema is missing: {path}")

    def semantic_validator(config: Mapping[str, Any], target: Path) -> None:
        # 语义校验由 app-local config_schema 独占；这里只把它的 ContractError 包成合同错误。
        try:
            config_schema.validate_config_mapping(config, config_type)
        except Exception as error:  # noqa: BLE001 - 统一包装为共享合同错误
            raise AdapterContractError(str(error)) from error

    def resolved_validator(experiment: Mapping[str, Any], dataset: Mapping[str, Any]) -> None:
        # ScanOdometry 的跨配置合同目前由 app-local bundle/manifest 入口闭合；共享层
        # 不需要理解其算法字段，因此这里保留一个无业务解释的 ABI 钩子。
        if not isinstance(experiment, Mapping) or not isinstance(dataset, Mapping):
            raise AdapterContractError("ScanOdometry resolved config pair must be mappings")

    return SchemaContract(
        config_type=config_type,
        schema_path=path,
        schema_sha256=sha256_file(path),
        semantic_validator=semantic_validator,
        resolved_validator=resolved_validator,
    )


def expand_arguments(resolved: Any, frame: Mapping[str, Any]) -> tuple[str, ...]:
    """展开 ScanOdometry 二进制的 argv。

    参数来自已通过 app-local manifest 校验的 frame entry。C++ 仍是 app-local developer
    preview，但它会重新读取文件并核对文件字节 SHA，避免只把 manifest 字段当作可信回显。
    """

    mode = _resolved_mode(resolved)
    dataset = getattr(resolved, "dataset", None)
    if not isinstance(dataset, Mapping):
        raise AdapterContractError("ScanOdometry resolved dataset must be a mapping")

    def frame_path(name: str) -> str:
        relative = _frame_field(frame, name)
        if not isinstance(relative, str) or not relative:
            raise AdapterPreflightError(f"ScanOdometry frame field {name!r} is invalid")
        root_env = dataset.get("root_env_var")
        configured_root = os.environ.get(root_env) if isinstance(root_env, str) else None
        root = Path(configured_root) if configured_root else APP_ROOT / "data/fixtures/synthetic-standard"
        path = (root / relative).resolve()
        if root.resolve() not in path.parents or not path.is_file():
            raise AdapterPreflightError(f"ScanOdometry input file does not exist: {relative}")
        return str(path)

    arguments = [
        mode,
        "--source-pcd", frame_path("source_pcd"),
        "--target-pcd", frame_path("target_pcd"),
        "--dataset-id", str(dataset.get("dataset_id", "")),
        "--frame-pair-id", str(_frame_field(frame, "frame_pair_id")),
        "--sequence-index", str(_frame_field(frame, "sequence_index")),
        "--source-frame-id", str(_frame_field(frame, "source_frame_id")),
        "--target-frame-id", str(_frame_field(frame, "target_frame_id")),
        "--source-cloud-sha256", str(_frame_field(frame, "source_cloud_sha256")),
        "--target-cloud-sha256", str(_frame_field(frame, "target_cloud_sha256")),
        "--source-sha256", str(_frame_field(frame, "source_sha256")),
    ]
    if mode == "provided":
        experiment = getattr(resolved, "experiment", None)
        algorithm = experiment.get("algorithm") if isinstance(experiment, Mapping) else None
        if not isinstance(algorithm, Mapping) or "distance_tolerance_m2" not in algorithm:
            raise AdapterContractError(
                "provided ScanOdometry experiment is missing distance_tolerance_m2")
        arguments.extend((
            "--distance-tolerance-m2", str(algorithm["distance_tolerance_m2"]),
        ))
        arguments.extend((
            "--correspondence-tsv", frame_path("correspondence_tsv"),
            "--correspondence-sha256", str(_frame_field(frame, "correspondence_sha256")),
        ))

    truth_pose = frame.get("truth_pose")
    if truth_pose is not None:
        if not isinstance(truth_pose, (list, tuple)) or len(truth_pose) != 16:
            raise AdapterContractError("ScanOdometry truth_pose must contain 16 values")
        arguments.extend(("--truth-pose", ",".join(str(float(value)) for value in truth_pose)))
    return tuple(arguments)


def _require_identity_match(record: Mapping[str, Any], identity: FrameIdentity) -> None:
    """校验 output 记录的身份与传入 ``FrameIdentity`` 一致，不一致即失败关闭。

    `output_contract` 已先校验五字段与 canonical pair identity；这里再校验共享 runner
    传入的兼容 `dataset_id`/`mode`/`source_sha256`，避免把另一帧的真实输出配进当前 frame。
    """

    problems = []
    if record["dataset_id"] != identity.dataset_id:
        problems.append(
            f"dataset_id {record['dataset_id']!r} != identity {identity.dataset_id!r}")
    if record["mode"] != identity.mode:
        problems.append(f"mode {record['mode']!r} != identity {identity.mode!r}")
    if record["source_sha256"] != identity.source_sha256:
        problems.append(
            f"source_sha256 {record['source_sha256']!r} != identity {identity.source_sha256!r}")
    if problems:
        raise AdapterContractError(
            "ScanOdometry output identity is inconsistent with the requested FrameIdentity: "
            + "; ".join(problems))


def parse_output(path: Path, identity: FrameIdentity) -> ParsedAppOutput:
    """解析一条 ScanOdometry JSONL 输出，转换为共享 envelope + app payload。

    身份校验：记录的 `dataset_id`、`mode`、`source_sha256` 必须与传入 ``FrameIdentity``
    一致，五个应用拥有的身份字段则逐字段透传到 app payload。
    """

    try:
        records = output_contract.load_strict_jsonl(Path(path))
    except Exception as error:  # noqa: BLE001 - 读取失败属于输入前置问题
        raise AdapterPreflightError(f"cannot read ScanOdometry output: {error}") from error
    if len(records) != 1:
        raise AdapterContractError(
            f"ScanOdometry output must contain exactly one record, not {len(records)}")
    record = records[0]
    try:
        output_contract.validate_phase4_output_record(record)
    except Exception as error:  # noqa: BLE001 - 形状违规属于合同错误
        raise AdapterContractError(str(error)) from error

    _require_identity_match(record, identity)

    timing_mode = str(record.get("timing_mode", "correctness"))
    status = "success" if record["status"] == "estimated" else "error"
    error_code = str(record["error_code"])
    error_message = "" if status == "success" else f"ScanOdometry result status: {record['status']}"
    envelope = CommonFrameEnvelope(
        schema_version=2,
        identity=identity,
        status=status,
        error_code=error_code,
        error_message=error_message,
        timing_mode="performance" if timing_mode == "performance" else "correctness",
        full_e2e_ms=float(record["full_e2e_ms"]) if status == "success" else None,
    )

    stage = dict(record["stage_ms"])
    attribution = dict(record["attribution_ms"])
    # correspondence_sha256：provided 必须为 SHA，pcl_icp 必须为 null；由 output 自带。
    correspondence = record.get("correspondence_sha256")
    payload = {
        "frame_pair_id": record["frame_pair_id"],
        "sequence_index": record["sequence_index"],
        "source_frame_id": record["source_frame_id"],
        "target_frame_id": record["target_frame_id"],
        "source_cloud_sha256": record["source_cloud_sha256"],
        "target_cloud_sha256": record["target_cloud_sha256"],
        "correspondence_sha256": correspondence,
        "truth_present": record["rotation_error_rad"] is not None,
        "result_status": record["status"],
        "correspondence_count": record["correspondence_count"],
        "iteration_count": record["iteration_count"],
        "converged": record["converged"],
        "estimated_pose": record["estimated_pose"],
        "mean_squared_residual_m2": record["mean_squared_residual_m2"],
        "rotation_error_rad": record["rotation_error_rad"],
        "translation_error_m": record["translation_error_m"],
        "eligible": record["eligible"],
        "search_call_attempted": record["search_call_attempted"],
        "call_attempted": record["call_attempted"],
        "stage_ms": stage,
        "registration_total_ms": record["registration_total_ms"],
        "pcl_call_ms": attribution["pcl_call_ms"],
        "app_bookkeeping_ms": attribution["app_bookkeeping_ms"],
    }
    if set(payload) != set(_PAYLOAD_FIELDS):
        raise AdapterContractError("ScanOdometry app payload field set drifted from the contract")
    if identity.mode == "provided" and not isinstance(correspondence, str):
        raise AdapterContractError(
            "provided ScanOdometry output must carry a correspondence SHA-256")
    if identity.mode == "pcl_icp" and correspondence is not None:
        raise AdapterContractError(
            "pcl_icp ScanOdometry output must not carry a correspondence SHA-256")
    return ParsedAppOutput(envelope=envelope, app_payload=payload)


def _thresholds(thresholds: Mapping[str, Any]) -> tuple[float, float, float]:
    required = ("rotation_max_rad", "translation_max_m", "residual_max_m2")
    if not isinstance(thresholds, Mapping) or any(name not in thresholds for name in required):
        raise AdapterContractError(
            "ScanOdometry comparator requires rotation_max_rad, translation_max_m and "
            "residual_max_m2 thresholds")
    values = []
    for name in required:
        value = thresholds[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AdapterContractError(f"ScanOdometry threshold {name} must be a number")
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            raise AdapterContractError(
                f"ScanOdometry threshold {name} must be finite and non-negative")
        values.append(number)
    return values[0], values[1], values[2]


def compare_correctness(
    baseline: ParsedAppOutput, candidate: ParsedAppOutput,
    thresholds: Mapping[str, Any],
) -> CorrectnessReport:
    """按冻结容差比较两侧 payload，返回共享 ``CorrectnessReport``。

    只比较 ScanOdometry 自己的业务域（旋转/平移误差、残差、状态），并把结果装进共享报告类型；
    这里不做配对或 finalize（那属于共享层）。
    """

    rotation_max, translation_max, residual_max = _thresholds(thresholds)
    left, right = baseline.app_payload, candidate.app_payload
    identity_ok = (
        baseline.envelope.identity.dataset_id == candidate.envelope.identity.dataset_id
        and baseline.envelope.identity.frame_id == candidate.envelope.identity.frame_id
        and baseline.envelope.identity.source_sha256
        == candidate.envelope.identity.source_sha256
    )
    status_ok = left["result_status"] == right["result_status"]

    def error_gate(name: str, key: str, limit: float) -> GateResult:
        a, b = left[key], right[key]
        if a is None or b is None:
            passed = a is None and b is None
            observed: Any = {"baseline": a, "candidate": b}
        else:
            observed = max(abs(float(a)), abs(float(b)))
            passed = observed <= limit
        return GateResult(name, "ScanOdometry result", observed, limit, "<=", passed,
                          "passed" if passed else "threshold failed")

    gates = (
        GateResult("frame_identity", "frame", {
            "baseline": [baseline.envelope.identity.dataset_id,
                         baseline.envelope.identity.frame_id,
                         baseline.envelope.identity.source_sha256],
            "candidate": [candidate.envelope.identity.dataset_id,
                          candidate.envelope.identity.frame_id,
                          candidate.envelope.identity.source_sha256],
        }, "exact", "==", identity_ok,
            "passed" if identity_ok else "frame/dataset/source identity mismatch"),
        GateResult("result_status", "ScanOdometry result", {
            "baseline": left["result_status"], "candidate": right["result_status"],
        }, "exact", "==", status_ok,
            "passed" if status_ok else "result status differs"),
        error_gate("rotation_error_rad", "rotation_error_rad", rotation_max),
        error_gate("translation_error_m", "translation_error_m", translation_max),
        error_gate("mean_squared_residual_m2", "mean_squared_residual_m2", residual_max),
    )
    correctness_pass = all(gate.passed for gate in gates)
    return CorrectnessReport(
        dataset_id=baseline.envelope.identity.dataset_id,
        frame_id=baseline.envelope.identity.frame_id,
        baseline_run_id=baseline.envelope.identity.run_id,
        candidate_run_id=candidate.envelope.identity.run_id,
        case=baseline.envelope.identity.case,
        gates=gates,
        correctness_pass=correctness_pass,
        quality_status="passed" if correctness_pass else "failed",
        eligible_for_performance=correctness_pass,
    )


def build_board_argv(
    resolved: Any, side: str, frame: Mapping[str, Any],
) -> BoardInvocation:
    """生成板卡部署 argv：与 ``expand_arguments`` 逐项一致，只允许加 binary/side 外壳。"""

    if side not in {"baseline", "candidate"}:
        raise AdapterContractError(f"ScanOdometry board side is invalid: {side!r}")
    arguments = expand_arguments(resolved, frame)
    identity = FrameIdentity(
        app_id="scan_odometry",
        dataset_id=str(getattr(resolved, "dataset", {}).get("dataset_id", "")),
        frame_id=str(_frame_field(frame, "frame_id")),
        source_sha256=str(_frame_field(frame, "source_sha256")),
        case=str(frame.get("case", "correctness")),
        mode=_resolved_mode(resolved),
        run_id=str(frame.get("run_id", "board")),
        side=side,
    )
    return BoardInvocation(argv=("scan_odometry", *arguments), identity=identity)
