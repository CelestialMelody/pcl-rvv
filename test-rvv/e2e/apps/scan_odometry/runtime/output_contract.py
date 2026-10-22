"""JSONL 输出合同与结果校验。

本文件做什么：严格读取 UTF-8 JSONL（拒绝重复 key、NaN/Inf、空行和非 object），计算真值
位姿误差并保留“无 truth 即 null”的语义，校验当前机器 JSONL 字段集合、非 estimated 的空值语义、
五字段 canonical pair identity、A+B 唯一性与两种计时视图的独立闭合。输入身份摘要保留，
结果 checksum/fingerprint 已从当前输出合同删除。

消费者：Phase 5 的 output parser / comparator，以及 app-local C++→Python round-trip 校验。

证据边界：只做形状与一致性校验，不产生性能结论，也不能把 QEMU 计时写成性能数据。
"""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from .contract_primitives import fail, reject_non_finite, validate_pose
from .frame_manifest import derive_source_sha256


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant {token}")


def _unique_object(pairs: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def load_strict_jsonl(path: Path) -> list[dict[str, Any]]:
    """读取严格 UTF-8 JSONL；每个非空行必须是无重复 key 的有限对象。"""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise fail(f"JSONL must be UTF-8: {path}") from error
    except OSError as error:
        raise fail(f"cannot read JSONL {path}: {error}") from error
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise fail(f"JSONL line {line_number} is empty")
        try:
            value = json.loads(
                line,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError) as error:
            raise fail(f"JSONL line {line_number} is invalid: {error}") from error
        if not isinstance(value, dict):
            raise fail(f"JSONL line {line_number} must be an object")
        reject_non_finite(value, f"line[{line_number}]")
        records.append(value)
    if not records:
        raise fail("JSONL must contain at least one object")
    return records


def compute_truth_errors(
    estimated_pose: object,
    truth_pose: object,
) -> dict[str, float | None]:
    """计算位姿误差；无 truth 时必须保留 JSON null 语义。"""

    estimate = validate_pose(estimated_pose, "estimated_pose")
    truth = validate_pose(truth_pose, "truth_pose", allow_null=True)
    if truth is None:
        return {"rotation_error_rad": None, "translation_error_m": None}
    assert estimate is not None
    translation_error = math.sqrt(sum((estimate[index] - truth[index]) ** 2 for index in (3, 7, 11)))
    estimate_rotation = [estimate[0:3], estimate[4:7], estimate[8:11]]
    truth_rotation = [truth[0:3], truth[4:7], truth[8:11]]
    relative_trace = sum(
        estimate_rotation[row][column] * truth_rotation[row][column]
        for row in range(3)
        for column in range(3)
    )
    cosine = max(-1.0, min(1.0, (relative_trace - 1.0) / 2.0))
    return {
        "rotation_error_rad": math.acos(cosine),
        "translation_error_m": translation_error,
    }


# ScanOdometry 当前机器 JSONL 字段合同。
#
# 顶层字段分为三类：frame 身份、pipeline 结果、计时。计时有两个视图，它们描述同一段时间的两种
# 切分，严禁相加；`io_ms` 与 `full_e2e_ms` 是共享区间，因此提升到顶层只出现一次。
_PHASE4_IDENTITY_FIELDS = (
    "dataset_id",
    "frame_pair_id",
    "sequence_index",
    "source_sha256",
    "target_sha256",
    "source_frame_id",
    "target_frame_id",
    "source_cloud_sha256",
    "target_cloud_sha256",
    "correspondence_sha256",
)
_PHASE4_RESULT_FIELDS = (
    "mode",
    "status",
    "error_code",
    "eligible",
    "search_call_attempted",
    "call_attempted",
    "converged",
    "correspondence_count",
    "iteration_count",
    "source_transform_call_count",
    "estimated_pose",
    "mean_squared_residual_m2",
    "last_search_mean_squared_distance_m2",
    "rotation_error_rad",
    "translation_error_m",
)
_PHASE4_SHARED_TIMING_FIELDS = ("io_ms", "full_e2e_ms", "registration_total_ms")
_PHASE4_STAGE_FIELDS = (
    "load_decode_ms",
    "validate_prepare_ms",
    "correspondence_build_ms",
    "rigid_svd_ms",
    "source_transform_ms",
    "residual_quality_ms",
    "orchestration_ms",
)
_PHASE4_ATTRIBUTION_FIELDS = ("pcl_call_ms", "app_bookkeeping_ms")
_PHASE4_FORBIDDEN_FIELDS = ("hit", "serialization_ms", "outer_wall_clock_ms")
_PHASE4_ESTIMATED = "estimated"
_PHASE4_MODES = {"provided", "pcl_icp"}
_PHASE4_STATUSES = {
    "estimated",
    "invalid_input",
    "insufficient_correspondences",
    "degenerate",
    "max_iterations_reached",
}
# 非 estimated 时两个 MSE 字段必须是 JSON null；默认 0.0 会与“零残差完美拟合”混淆。
_PHASE4_NULL_ON_FAILURE_FIELDS = (
    "estimated_pose",
    "mean_squared_residual_m2",
    "last_search_mean_squared_distance_m2",
)
_IDENTIFIER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_output_identity(record: Mapping[str, Any], mode: str) -> None:
    """校验输出身份仍由 manifest 的五个真实成员组成，而不是只看字段形状。"""

    dataset_id = record["dataset_id"]
    if not isinstance(dataset_id, str) or _IDENTIFIER_RE.fullmatch(dataset_id) is None:
        raise fail("dataset_id must be a lowercase identifier")
    sequence_index = record["sequence_index"]
    if isinstance(sequence_index, bool) or not isinstance(sequence_index, int) or sequence_index < 0:
        raise fail("sequence_index must be a non-negative integer")
    source_frame_id = record["source_frame_id"]
    target_frame_id = record["target_frame_id"]
    for name, value in (("source_frame_id", source_frame_id), ("target_frame_id", target_frame_id)):
        if not isinstance(value, str) or _IDENTIFIER_RE.fullmatch(value) is None:
            raise fail(f"{name} must be a lowercase identifier")
    expected_pair = f"{dataset_id}:{sequence_index}:{source_frame_id}->{target_frame_id}"
    if record["frame_pair_id"] != expected_pair:
        raise fail("frame_pair_id does not match the canonical source/target identity")

    for name in ("source_cloud_sha256", "target_cloud_sha256"):
        value = record[name]
        if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
            raise fail(f"{name} must be a lowercase SHA-256")
    if record["target_sha256"] != record["target_cloud_sha256"]:
        raise fail("target_sha256 must match target_cloud_sha256")

    correspondence = record["correspondence_sha256"]
    if mode == "provided":
        if not isinstance(correspondence, str) or _SHA256_RE.fullmatch(correspondence) is None:
            raise fail("provided correspondence_sha256 must be a lowercase SHA-256")
    elif correspondence is not None:
        raise fail("pcl_icp correspondence_sha256 must be null")

    expected_source = derive_source_sha256({
        "dataset_id": dataset_id,
        "frame_pair_id": record["frame_pair_id"],
        "mode": mode,
        "source_cloud_sha256": record["source_cloud_sha256"],
        "source_frame_id": source_frame_id,
        "target_cloud_sha256": record["target_cloud_sha256"],
        "target_frame_id": target_frame_id,
        **({"correspondence_sha256": correspondence} if mode == "provided" else {}),
    })
    if record["source_sha256"] != expected_source:
        raise fail("source_sha256 does not match the canonical pair identity")


def _require_non_negative_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise fail(f"{field_name} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise fail(f"{field_name} must be a finite non-negative number")
    return number


def validate_phase4_output_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """校验一条 Phase 4 JSONL 记录；不合法时抛出 ``ContractError``。

    检查字段集合、非 estimated 的空值语义、A+B 唯一性、两种计时视图的闭合关系，以及应用不得
    自报的字段。该函数只做形状与一致性校验，不产生性能结论。
    """

    if not isinstance(record, Mapping):
        raise fail("output record must be an object")
    expected = (
        set(_PHASE4_IDENTITY_FIELDS)
        | set(_PHASE4_RESULT_FIELDS)
        | set(_PHASE4_SHARED_TIMING_FIELDS)
        | {"stage_ms", "attribution_ms"}
    )
    actual = set(record)
    missing = sorted(expected - actual)
    if missing:
        raise fail(f"output record is missing fields: {missing}")
    extra = sorted(actual - expected)
    if extra:
        raise fail(f"output record has unexpected fields: {extra}")

    for field in _PHASE4_FORBIDDEN_FIELDS:
        if field in record:
            raise fail(f"output record must not self-report {field}")

    stage = record["stage_ms"]
    attribution = record["attribution_ms"]
    if not isinstance(stage, Mapping) or set(stage) != set(_PHASE4_STAGE_FIELDS):
        raise fail("stage_ms must contain exactly the frozen exclusive stages")
    if not isinstance(attribution, Mapping) or set(attribution) != set(
        _PHASE4_ATTRIBUTION_FIELDS
    ):
        raise fail("attribution_ms must contain exactly the frozen attribution fields")

    mode = record["mode"]
    status = record["status"]
    if mode not in _PHASE4_MODES:
        raise fail(f"output record has unknown mode: {mode!r}")
    if status not in _PHASE4_STATUSES:
        raise fail(f"output record has unknown status: {status!r}")
    _validate_output_identity(record, mode)
    for field in ("eligible", "search_call_attempted", "call_attempted", "converged"):
        if not isinstance(record[field], bool):
            raise fail(f"{field} must be a boolean")

    if not isinstance(record["error_code"], str) or not record["error_code"]:
        raise fail("error_code must be a non-empty string")
    if status == _PHASE4_ESTIMATED and record["error_code"] != "none":
        raise fail("estimated record must use error_code=none")
    if status != _PHASE4_ESTIMATED and record["error_code"] == "none":
        raise fail("non-estimated record must use a non-none error_code")

    if status != _PHASE4_ESTIMATED:
        for field in _PHASE4_NULL_ON_FAILURE_FIELDS:
            if record[field] is not None:
                raise fail(
                    f"non-estimated status must emit null for {field}, not {record[field]!r}"
                )
        if record["converged"]:
            raise fail("a non-estimated record cannot report converged")
    else:
        if not record["eligible"] or record["estimated_pose"] is None:
            raise fail("estimated record must be eligible and include estimated_pose")
        validate_pose(record["estimated_pose"], "estimated_pose")
        if mode == "pcl_icp" and not record["converged"]:
            raise fail("estimated pcl_icp record must report converged")

    if (record["rotation_error_rad"] is None) != (record["translation_error_m"] is None):
        raise fail("truth error fields must be both null or both numeric")
    if record["rotation_error_rad"] is not None:
        _require_non_negative_number(record["rotation_error_rad"], "rotation_error_rad")
        _require_non_negative_number(record["translation_error_m"], "translation_error_m")

    for field in ("correspondence_count", "iteration_count", "source_transform_call_count"):
        value = record[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise fail(f"{field} must be a non-negative integer")

    if status == _PHASE4_ESTIMATED:
        _require_non_negative_number(
            record["mean_squared_residual_m2"], "mean_squared_residual_m2"
        )
        _require_non_negative_number(
            record["last_search_mean_squared_distance_m2"],
            "last_search_mean_squared_distance_m2",
        )

    io_ms = _require_non_negative_number(record["io_ms"], "io_ms")
    full_e2e_ms = _require_non_negative_number(record["full_e2e_ms"], "full_e2e_ms")
    registration_total_ms = _require_non_negative_number(
        record["registration_total_ms"], "registration_total_ms"
    )
    stage_values = {
        name: _require_non_negative_number(stage[name], f"stage_ms.{name}")
        for name in _PHASE4_STAGE_FIELDS
    }
    attribution_values = {
        name: _require_non_negative_number(attribution[name], f"attribution_ms.{name}")
        for name in _PHASE4_ATTRIBUTION_FIELDS
    }

    # A+B 唯一由 correspondence build 与 rigid SVD 组成。
    expected_total = (
        stage_values["correspondence_build_ms"] + stage_values["rigid_svd_ms"]
    )
    if abs(registration_total_ms - expected_total) > 1e-6:
        raise fail("registration_total_ms must equal correspondence_build_ms + rigid_svd_ms")

    tolerance = max(0.05, full_e2e_ms * 0.05)
    stage_sum = io_ms + sum(stage_values.values())
    if abs(stage_sum - full_e2e_ms) > tolerance:
        raise fail("exclusive stages do not close to full_e2e_ms")
    attribution_sum = io_ms + sum(attribution_values.values())
    if abs(attribution_sum - full_e2e_ms) > tolerance:
        raise fail("attribution view does not close to full_e2e_ms")

    return deepcopy(dict(record))
