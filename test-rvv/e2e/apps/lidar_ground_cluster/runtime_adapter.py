"""GroundCluster（地面分割与聚类）的共享 RuntimeAdapter。

本文件做什么：把 ``apps.lidar_ground_cluster.runtime`` 包的 app-local 运行逻辑转换为共享
``runner.app_registry`` 定义的 RuntimeAdapter ABI（运行时适配器接口）。它只做**输入/输出转换、
异常包装和委托**：ROI、SAC、clustering、quality、FrameRecord 和 argv 业务逻辑全部留在
``runtime`` 包，本文件不复制任何一份。

导入约定：

- 本文件由共享 loader 用 ``importlib.util.spec_from_file_location`` 动态加载，应用目录**不在**
  ``sys.path`` 内，因此对 app-local support 只能使用**静态绝对导入**
  ``from apps.lidar_ground_cluster.runtime import ...``（E2E 根在 ``sys.path``）；
- 禁止修改 ``sys.path``，禁止 ``importlib`` / ``__import__`` 或任何动态 app-local import。

应用业务模式：GroundCluster 没有 ScanOdometry 的 ``provided|pcl_icp`` 概念，它的业务模式来自
dataset adapter（``synthetic_pcd`` / ``semantickitti``）。共享 ABI 只要求 ``mode`` 非空，本文件
在这里自校 GroundCluster 自己的模式域。

共享 ABI 边界：``ParsedAppOutput.app_payload`` 只承载 GroundCluster 自己的业务字段；公共 envelope
只放跨应用执行、身份、状态和性能聚合所需字段。共享 dataclass 不新增任何应用专属字段。

证据边界：本文件只证明 ABI 转换与委托；它不调用 PCL，不证明 RVV 路径命中，也不产生性能结论。
"""

from __future__ import annotations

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

from apps.lidar_ground_cluster.runtime import (
    argument_expansion,
    board_arguments,
    config_schema,
    contract_primitives,
    correctness_comparator,
    output_parsing,
)

# GroundCluster 的业务模式域：来自 dataset adapter。共享 ABI 不含该枚举。
MODES = ("synthetic_pcd", "semantickitti")
SCHEMA_ROOT = contract_primitives.SCHEMA_ROOT


def _resolved_mode(resolved: Any) -> str:
    """从 resolved config 读取 GroundCluster 业务模式并自校。"""

    dataset = getattr(resolved, "dataset", None)
    adapter = dataset.get("adapter") if isinstance(dataset, Mapping) else None
    if adapter not in MODES:
        raise AdapterContractError(
            f"GroundCluster dataset adapter must be one of {', '.join(MODES)}, not {adapter!r}")
    return adapter


def _wrap(error: Exception) -> AdapterContractError:
    return AdapterContractError(str(error))


def schema_provider(config_type: str) -> SchemaContract:
    """返回 GroundCluster dataset/experiment 的 app-local schema 合同。"""

    if config_type not in {"dataset", "experiment"}:
        raise AdapterContractError(f"unknown GroundCluster config type: {config_type!r}")
    path = SCHEMA_ROOT / f"{config_type}.schema.yaml"
    if not path.is_file():
        raise AdapterContractError(f"GroundCluster app-local schema is missing: {path}")

    def semantic_validator(config: Mapping[str, Any], target: Path) -> None:
        # 语义校验由 app-local runtime 包独占；这里只把它的错误包成共享合同错误。
        try:
            config_schema.validate_config_mapping(config, config_type)
        except Exception as error:  # noqa: BLE001 - 统一包装为共享合同错误
            raise _wrap(error) from error

    def resolved_validator(experiment: Mapping[str, Any], dataset: Mapping[str, Any]) -> None:
        try:
            config_schema.validate_resolved_pair(experiment, dataset)
        except Exception as error:  # noqa: BLE001 - app-local errors cross the ABI boundary
            raise _wrap(error) from error

    return SchemaContract(
        config_type=config_type,
        schema_path=path,
        schema_sha256=contract_primitives.sha256_file(path),
        semantic_validator=semantic_validator,
        resolved_validator=resolved_validator,
    )


def expand_arguments(resolved: Any, frame: Mapping[str, Any]) -> tuple[str, ...]:
    """展开 GroundCluster 二进制 argv（委托 runtime 包）。"""

    _resolved_mode(resolved)
    try:
        manifest_path, _ = _manifest_for(resolved)
        runtime_frame = dict(frame)
        # SemanticKITTI frame manifests expose point_file/label_file; the
        # GroundCluster app-local argument expander consumes its normalized
        # pcd/truth names. This translation remains app-local.
        if "pcd" not in runtime_frame and "point_file" in runtime_frame:
            runtime_frame["pcd"] = runtime_frame["point_file"]
        if "truth" not in runtime_frame and "label_file" in runtime_frame:
            runtime_frame["truth"] = runtime_frame["label_file"]
        if "pcd" in runtime_frame and "truth" in runtime_frame:
            root_env = resolved.dataset.get("root_env_var")
            # synthetic frame paths are relative to the manifest directory; the shared
            # QEMU environment also exports PCL_E2E_DATA_ROOT for generic config handling,
            # but that root is the E2E repository and must not replace the manifest root.
            if resolved.dataset.get("adapter") == "synthetic_pcd":
                root = manifest_path.parent.resolve()
            else:
                root = (Path(os.environ[str(root_env)]).resolve()
                        if isinstance(root_env, str) and os.environ.get(root_env)
                        else manifest_path.parent.resolve())
            if not (root / str(runtime_frame["pcd"])).resolve().is_file() or not (
                    root / str(runtime_frame["truth"])).resolve().is_file():
                raise AdapterPreflightError(
                    f"GroundCluster frame input or truth file does not exist: {runtime_frame.get('frame_id')}")
        arguments = argument_expansion.expand_arguments_data(
            resolved, manifest_path, runtime_frame,
            str(frame.get("_timing_mode", "correctness")))
    except AdapterPreflightError:
        raise
    except FileNotFoundError as error:
        raise AdapterPreflightError(str(error)) from error
    except Exception as error:  # noqa: BLE001 - 业务/合同错误统一包装
        raise _wrap(error) from error
    return tuple(arguments)


def _manifest_for(resolved: Any) -> tuple[Path, Mapping[str, Any]]:
    """定位 frame manifest；缺失声明的输入时抛出 ``AdapterPreflightError``。"""

    dataset = resolved.dataset
    configured = dataset.get("frame_manifest")
    if not isinstance(configured, str) or not configured:
        raise AdapterPreflightError("GroundCluster dataset.frame_manifest is missing")
    root_env = dataset.get("root_env_var")
    configured_root = os.environ.get(root_env) if isinstance(root_env, str) else None
    candidate = Path(configured)
    if not candidate.is_absolute():
        # GroundCluster 的 frame_manifest 是相对 E2E 根的仓库路径（与共享
        # `_resolve_frame_manifest` 一致）；只有配置了 root env 时才相对该根解析。
        e2e_root = contract_primitives.APP_ROOT.parents[1]
        candidate = (Path(configured_root) / candidate
                     if configured_root else e2e_root / candidate)
    candidate = candidate.resolve()
    if not candidate.is_file():
        raise AdapterPreflightError(f"GroundCluster frame manifest does not exist: {candidate}")
    return candidate, dataset


def parse_output(path: Path, identity: FrameIdentity) -> ParsedAppOutput:
    """解析一条 GroundCluster JSONL 输出，转换为共享 envelope + app payload。

    身份校验：GroundCluster C++ 记录自带 `dataset_id`、`frame_id`、`source_sha256`，三者必须与
    传入 ``FrameIdentity`` 一致，否则失败关闭——避免共享正确性流程把记录配到错误的 frame 身份上。
    """

    try:
        records = output_parsing.load_strict_jsonl(Path(path))
    except Exception as error:  # noqa: BLE001 - 读取失败属于输入前置问题
        raise AdapterPreflightError(f"cannot read GroundCluster output: {error}") from error
    if len(records) != 1:
        raise AdapterContractError(
            f"GroundCluster output must contain exactly one record, not {len(records)}")
    try:
        record = output_parsing.parse_payload(
            records[0], run_id=identity.run_id, case=identity.case)
    except Exception as error:  # noqa: BLE001 - 形状违规属于合同错误
        raise _wrap(error) from error

    problems = []
    observed_dataset = record.dataset_id
    observed_frame = record.frame_id
    observed_source = record.source_sha256
    if observed_dataset != identity.dataset_id:
        problems.append(
            f"dataset_id {observed_dataset!r} != identity {identity.dataset_id!r}")
    if observed_frame != identity.frame_id:
        problems.append(f"frame_id {observed_frame!r} != identity {identity.frame_id!r}")
    if observed_source != identity.source_sha256:
        problems.append(
            f"source_sha256 {observed_source!r} != identity {identity.source_sha256!r}")
    if problems:
        raise AdapterContractError(
            "GroundCluster output identity is inconsistent with the requested FrameIdentity: "
            + "; ".join(problems))

    status = "success"
    envelope = CommonFrameEnvelope(
        schema_version=2,
        identity=identity,
        status=status,
        error_code="none",
        error_message="",
        timing_mode="correctness",
        full_e2e_ms=float(records[0]["full_e2e_ms"]),
    )
    payload = {
        "counts": record.counts.to_dict(),
        "plane_coefficients": list(record.plane_coefficients),
        "clusters": [
            {"members": [list(member) for member in cluster.members],
             "centroid": list(cluster.centroid)}
            for cluster in record.clusters
        ],
        "quality_status": record.quality_status,
        "semantic_capability": record.semantic_quality.capability,
        "instance_capability": record.instance_quality.capability,
        "stage_ms": dict(records[0]["stage_ms"]),
        # comparator 需要完整 app-local 记录（members/quality 等）才能逐字段判定；
        # 这里以对象引用携带，避免在共享 payload 里重复定义一套 Ground 结构。
        "ground_frame_record": record,
    }
    return ParsedAppOutput(envelope=envelope, app_payload=payload)


def compare_correctness(
    baseline: ParsedAppOutput, candidate: ParsedAppOutput,
    thresholds: Mapping[str, Any],
) -> CorrectnessReport:
    """按冻结容差比较两侧 GroundCluster payload，返回共享 ``CorrectnessReport``。

    委托 ``runtime`` 包的 ``compare_payloads`` 完成全部 GroundCluster 业务判定，本文件只把
    app-local 结果转成共享报告类型。两侧 payload 需携带完整的 app-local 记录（由共享消费者
    通过 ``parse_output`` 得到后传入）。
    """

    left, right = _as_records(baseline), _as_records(candidate)
    if not isinstance(thresholds, Mapping):
        raise AdapterContractError("GroundCluster comparator requires a thresholds mapping")
    try:
        parsed = output_parsing.GroundThresholds.from_mapping(thresholds)
        comparison = correctness_comparator.compare_payloads(left, right, parsed)
    except Exception as error:  # noqa: BLE001 - 统一包装为共享合同错误
        raise _wrap(error) from error

    gates = tuple(
        GateResult(gate.name, gate.domain, gate.observed, gate.threshold,
                   gate.relation, gate.passed, gate.reason)
        for gate in comparison.gates
    )
    return CorrectnessReport(
        dataset_id=comparison.dataset_id,
        frame_id=comparison.frame_id,
        baseline_run_id=comparison.baseline_run_id,
        candidate_run_id=comparison.candidate_run_id,
        case=comparison.case,
        gates=gates,
        correctness_pass=comparison.correctness_pass,
        quality_status=comparison.quality_status,
        eligible_for_performance=comparison.eligible_for_performance,
    )


def _as_records(parsed: ParsedAppOutput) -> output_parsing.GroundFrameRecord:
    """把 ``ParsedAppOutput`` 还原为 app-local 记录，供 comparator 使用。"""

    payload = parsed.app_payload
    record = payload.get("ground_frame_record")
    if not isinstance(record, output_parsing.GroundFrameRecord):
        raise AdapterContractError(
            "GroundCluster comparator requires ParsedAppOutput carrying a ground_frame_record")
    return record


def build_board_argv(
    resolved: Any, side: str, frame: Mapping[str, Any],
) -> BoardInvocation:
    """生成板卡部署 argv（委托 runtime 包）。"""

    if side not in {"baseline", "candidate"}:
        raise AdapterContractError(f"GroundCluster board side is invalid: {side!r}")
    try:
        manifest_path, _ = _manifest_for(resolved)
        arguments = board_arguments.build_board_arguments_data(
            resolved, manifest_path, frame, side)
    except AdapterPreflightError:
        raise
    except Exception as error:  # noqa: BLE001 - 统一包装为共享合同错误
        raise _wrap(error) from error
    identity = FrameIdentity(
        app_id="lidar_ground_cluster",
        dataset_id=str(getattr(resolved, "dataset", {}).get("dataset_id", "")),
        frame_id=str(frame["frame_id"]),
        source_sha256=str(frame["source_sha256"]),
        case=str(frame.get("case", "correctness")),
        mode=_resolved_mode(resolved),
        run_id=str(frame.get("run_id", "board")),
        side=side,
    )
    return BoardInvocation(argv=("lidar_ground_cluster", *arguments), identity=identity)
