"""GroundCluster 输出解析与 app-local payload 类型。

本文件做什么：承接 ``runner/models.py::FrameRecord`` 的 GroundCluster 专属输出解析，包含严格 JSONL 读取、
binary/semantic/instance 质量解析、聚类与平面类型，以及 ``parse_payload`` 输出合同校验。

本文件承接共享层 ``runner/models.py`` 中 GroundCluster 分支的行为；它是该应用输出解析的 app-local
真相源，不导入 ``runner``。

证据边界：只证明输出形状与数值合同；不调用 PCL，不证明 RVV 命中，也不产生性能结论。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping

from .contract_primitives import (
    CAPABILITIES,
    FIXED_6_DECIMAL_ABS_TOLERANCE,
    HEX64,
    METRIC_STATUSES,
    fail,
    reject_non_finite,
)

def _integer(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise fail(f"{name} must be an integer >= {minimum}")
    return value


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise fail(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise fail(f"{name} must be finite")
    return result


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise fail(f"{name} must be an object")
    return value


def _sequence(value: Any, name: str) -> list[Any] | tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise fail(f"{name} must be an array")
    return value


def _keys(value: Mapping[str, Any], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise fail(f"{name} fields do not match the correctness schema")


def _enum(value: Any, choices: set[str], name: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise fail(f"{name} is invalid")
    return value


def _nullable_integer(value: Any, name: str) -> int | None:
    return None if value is None else _integer(value, name)


def _nullable_number(value: Any, name: str, *, unit_interval: bool = False) -> float | None:
    if value is None:
        return None
    result = _number(value, name)
    if unit_interval and not 0.0 <= result <= 1.0:
        raise fail(f"{name} must be within [0, 1]")
    return result


def _voxel_key(value: Any, name: str) -> tuple[int, int, int]:
    values = _sequence(value, name)
    if len(values) != 3:
        raise fail(f"{name} must contain three integers")
    return tuple(_integer(item, name, minimum=-(2**31)) for item in values)  # type: ignore[return-value]


def _check_serialized_ratio(
    actual: float | None, numerator: int, denominator: int, name: str
) -> None:
    expected = None if denominator == 0 else numerator / denominator
    if expected is None:
        if actual is not None:
            raise fail(f"{name} must be null when its denominator is zero")
        return
    if actual is None:
        raise fail(f"{name} must be numeric when its denominator is non-zero")
    if not math.isclose(actual, expected, rel_tol=0.0,
                        abs_tol=FIXED_6_DECIMAL_ABS_TOLERANCE):
        raise fail(f"{name} does not match its numerator and denominator")


def _reject_json_constant(value: str) -> None:
    raise fail(f"non-standard JSON number is forbidden: {value}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise fail(f"duplicate JSON object key: {key}")
        result[key] = value
    return result

# --------------------------------------------------------------------------------------
# 职责 3：输出解析与 app-local payload 类型
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GroundFrameCounts:
    input: int
    cleaned: int
    roi: int
    voxel: int
    ground: int
    obstacle: int

    def to_dict(self) -> dict[str, int]:
        return {
            "input": self.input, "cleaned": self.cleaned, "roi": self.roi,
            "voxel": self.voxel, "ground": self.ground, "obstacle": self.obstacle,
        }


@dataclass(frozen=True)
class GroundVoxelProvenance:
    key: tuple[int, int, int]
    centroid_index: int
    contributors: tuple[int, ...]
    truth_semantic: str | None
    truth_instance_ids: tuple[int, ...] | None


@dataclass(frozen=True)
class GroundMaskValue:
    key: tuple[int, int, int]
    ground: bool


@dataclass(frozen=True)
class GroundClusterRecord:
    members: tuple[tuple[int, int, int], ...]
    centroid: tuple[float, float, float]


@dataclass(frozen=True)
class GroundBinaryQuality:
    tp: int | None
    fp: int | None
    fn: int | None
    precision: float | None
    recall: float | None
    f1: float | None


@dataclass(frozen=True)
class GroundSemanticQuality:
    capability: str
    status: str
    truth_present: bool
    labeled_numerator: int | None
    eligible_denominator: int | None
    coverage: float | None
    ground: GroundBinaryQuality
    obstacle: GroundBinaryQuality


@dataclass(frozen=True)
class GroundInstanceQuality:
    capability: str
    status: str
    truth_present: bool
    labeled_numerator: int | None
    eligible_denominator: int | None
    coverage: float | None
    truth_instance_count: int | None
    predicted_instance_count: int | None
    matched_instance_count: int | None
    matching_rate: float | None
    false_merges: int | None
    false_splits: int | None
    matched_centroid_error_m: float | None
    matched_size_error_points: float | None


@dataclass(frozen=True)
class GroundFrameRecord:
    """GroundCluster 一帧 correctness 输出的 app-local payload 类型。"""

    dataset_id: str
    frame_id: str
    source_sha256: str
    counts: GroundFrameCounts
    cleaned_source_point_ids: tuple[int, ...]
    roi_source_point_ids: tuple[int, ...]
    voxel_provenance: tuple[GroundVoxelProvenance, ...]
    plane_coefficients: tuple[float, float, float, float]
    ground_mask: tuple[GroundMaskValue, ...]
    clusters: tuple[GroundClusterRecord, ...]
    quality_status: str
    quality_required_failure: bool
    quality_errors: tuple[str, ...]
    semantic_quality: GroundSemanticQuality
    instance_quality: GroundInstanceQuality
    run_id: str = "unknown"
    case: str = "unknown"


@dataclass(frozen=True)
class GroundThresholds:
    ground_jaccard_min: float = 0.999
    plane_angle_max_rad: float = 1.0e-4
    plane_offset_max_m: float = 1.0e-3
    cluster_count_delta_max: int = 1
    cluster_iou_min: float = 0.99
    centroid_error_max_m: float = 1.0e-3

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "GroundThresholds":
        _keys(value, {
            "ground_jaccard_min", "plane_angle_max_rad", "plane_offset_max_m",
            "cluster_count_delta_max", "cluster_iou_min", "centroid_error_max_m",
        }, "correctness")
        return cls(
            ground_jaccard_min=float(value["ground_jaccard_min"]),
            plane_angle_max_rad=float(value["plane_angle_max_rad"]),
            plane_offset_max_m=float(value["plane_offset_max_m"]),
            cluster_count_delta_max=int(value["cluster_count_delta_max"]),
            cluster_iou_min=float(value["cluster_iou_min"]),
            centroid_error_max_m=float(value["centroid_error_max_m"]),
        )


def _parse_binary_quality(raw: Any, name: str, *, available: bool) -> GroundBinaryQuality:
    value = _mapping(raw, name)
    _keys(value, {"tp", "fp", "fn", "precision", "recall", "f1"}, name)
    parsed = GroundBinaryQuality(
        _nullable_integer(value["tp"], f"{name}.tp"),
        _nullable_integer(value["fp"], f"{name}.fp"),
        _nullable_integer(value["fn"], f"{name}.fn"),
        _nullable_number(value["precision"], f"{name}.precision", unit_interval=True),
        _nullable_number(value["recall"], f"{name}.recall", unit_interval=True),
        _nullable_number(value["f1"], f"{name}.f1", unit_interval=True),
    )
    counts = (parsed.tp, parsed.fp, parsed.fn)
    rates = (parsed.precision, parsed.recall, parsed.f1)
    if available and any(item is None for item in counts):
        raise fail(f"{name} available counts must be numeric")
    if not available and any(item is not None for item in counts + rates):
        raise fail(f"{name} unavailable metrics must be null")
    if available:
        assert parsed.tp is not None and parsed.fp is not None and parsed.fn is not None
        _check_serialized_ratio(parsed.precision, parsed.tp, parsed.tp + parsed.fp, f"{name}.precision")
        _check_serialized_ratio(parsed.recall, parsed.tp, parsed.tp + parsed.fn, f"{name}.recall")
        _check_serialized_ratio(parsed.f1, 2 * parsed.tp,
                                2 * parsed.tp + parsed.fp + parsed.fn, f"{name}.f1")
    return parsed


def _parse_semantic_quality(raw: Any) -> GroundSemanticQuality:
    value = _mapping(raw, "quality.semantic")
    _keys(value, {"capability", "status", "truth_present", "labeled_numerator",
                  "eligible_denominator", "coverage", "ground", "obstacle"},
          "quality.semantic")
    capability = _enum(value["capability"], CAPABILITIES, "quality.semantic.capability")
    status = _enum(value["status"], METRIC_STATUSES, "quality.semantic.status")
    if type(value["truth_present"]) is not bool:
        raise fail("quality.semantic.truth_present must be boolean")
    truth_present = value["truth_present"]
    available = status == "available"
    numerator = _nullable_integer(value["labeled_numerator"], "quality.semantic.labeled_numerator")
    denominator = _nullable_integer(value["eligible_denominator"], "quality.semantic.eligible_denominator")
    coverage = _nullable_number(value["coverage"], "quality.semantic.coverage", unit_interval=True)
    if available and (numerator is None or denominator is None or coverage is None):
        raise fail("available semantic quality requires numeric coverage fields")
    if not available and any(item is not None for item in (numerator, denominator, coverage)):
        raise fail("unavailable semantic quality fields must be null")
    if numerator is not None and denominator is not None and numerator > denominator:
        raise fail("semantic labeled numerator exceeds eligible denominator")
    if available:
        assert numerator is not None and denominator is not None
        _check_serialized_ratio(coverage, numerator, denominator, "quality.semantic.coverage")
    if capability == "absent" and status != "not_available":
        raise fail("absent semantic capability must be not_available")
    if capability == "absent" and truth_present:
        raise fail("absent semantic capability forbids truth presence")
    if capability == "required" and not truth_present:
        raise fail("required semantic capability requires truth presence")
    if available and not truth_present:
        raise fail("available semantic quality requires truth presence")
    if not truth_present and status != "not_available":
        raise fail("missing semantic truth must be not_available")
    return GroundSemanticQuality(
        capability, status, truth_present, numerator, denominator, coverage,
        _parse_binary_quality(value["ground"], "quality.semantic.ground", available=available),
        _parse_binary_quality(value["obstacle"], "quality.semantic.obstacle", available=available),
    )


def _parse_instance_quality(raw: Any) -> GroundInstanceQuality:
    value = _mapping(raw, "quality.instance")
    names = {
        "capability", "status", "truth_present", "labeled_numerator", "eligible_denominator",
        "coverage", "truth_instance_count", "predicted_instance_count",
        "matched_instance_count", "matching_rate", "false_merges", "false_splits",
        "matched_centroid_error_m", "matched_size_error_points",
    }
    _keys(value, names, "quality.instance")
    capability = _enum(value["capability"], CAPABILITIES, "quality.instance.capability")
    status = _enum(value["status"], METRIC_STATUSES, "quality.instance.status")
    if type(value["truth_present"]) is not bool:
        raise fail("quality.instance.truth_present must be boolean")
    truth_present = value["truth_present"]
    available = status == "available"
    integers = {
        name: _nullable_integer(value[name], f"quality.instance.{name}")
        for name in ("labeled_numerator", "eligible_denominator", "truth_instance_count",
                     "predicted_instance_count", "matched_instance_count",
                     "false_merges", "false_splits")
    }
    numbers = {
        "coverage": _nullable_number(value["coverage"], "quality.instance.coverage", unit_interval=True),
        "matching_rate": _nullable_number(value["matching_rate"], "quality.instance.matching_rate", unit_interval=True),
        "matched_centroid_error_m": _nullable_number(value["matched_centroid_error_m"], "quality.instance.matched_centroid_error_m"),
        "matched_size_error_points": _nullable_number(value["matched_size_error_points"], "quality.instance.matched_size_error_points"),
    }
    if available:
        required = tuple(integers.values()) + (numbers["coverage"], numbers["matching_rate"])
        if any(item is None for item in required):
            raise fail("available instance quality requires numeric fields")
    elif any(item is not None for item in tuple(integers.values()) + tuple(numbers.values())):
        raise fail("unavailable instance quality fields must be null")
    numerator = integers["labeled_numerator"]
    denominator = integers["eligible_denominator"]
    if numerator is not None and denominator is not None and numerator > denominator:
        raise fail("instance labeled numerator exceeds eligible denominator")
    matched = integers["matched_instance_count"]
    truth_count = integers["truth_instance_count"]
    predicted_count = integers["predicted_instance_count"]
    if matched is not None and (matched > truth_count or matched > predicted_count):
        raise fail("matched instance count exceeds truth or predicted count")
    if numbers["matched_centroid_error_m"] is not None and numbers["matched_centroid_error_m"] < 0:
        raise fail("matched centroid error must be non-negative")
    if numbers["matched_size_error_points"] is not None and numbers["matched_size_error_points"] < 0:
        raise fail("matched size error must be non-negative")
    if available:
        assert numerator is not None and denominator is not None
        assert matched is not None and truth_count is not None
        _check_serialized_ratio(numbers["coverage"], numerator, denominator, "quality.instance.coverage")
        _check_serialized_ratio(numbers["matching_rate"], matched, truth_count, "quality.instance.matching_rate")
        errors = (numbers["matched_centroid_error_m"], numbers["matched_size_error_points"])
        if matched == 0 and any(item is not None for item in errors):
            raise fail("instance match errors must be null when matched count is zero")
        if matched != 0 and any(item is None for item in errors):
            raise fail("instance match errors must be numeric when matched count is non-zero")
    if capability == "absent" and status != "not_available":
        raise fail("absent instance capability must be not_available")
    if capability == "absent" and truth_present:
        raise fail("absent instance capability forbids truth presence")
    if capability == "required" and not truth_present:
        raise fail("required instance capability requires truth presence")
    if available and not truth_present:
        raise fail("available instance quality requires truth presence")
    return GroundInstanceQuality(
        capability, status, truth_present, numerator, denominator, numbers["coverage"],
        integers["truth_instance_count"], predicted_count, matched, numbers["matching_rate"],
        integers["false_merges"], integers["false_splits"],
        numbers["matched_centroid_error_m"], numbers["matched_size_error_points"],
    )


def parse_payload(
    raw: Mapping[str, Any], *, run_id: str = "unknown", case: str = "unknown",
) -> GroundFrameRecord:
    """严格解析一条 GroundCluster correctness 记录（原 ``FrameRecord.from_mapping``）。"""

    value = _mapping(raw, "frame record")
    required = {
        "status", "error", "dataset_id", "frame_id", "source_sha256", "sac_seed",
        "timing_mode", "counts", "cleaned_source_point_ids", "roi_source_point_ids",
        "voxel_provenance", "plane_coefficients", "ground_mask", "clusters", "quality",
        "stage_ms", "compute_only_ms", "serialization_ms", "full_e2e_ms",
    }
    actual = set(value)
    if set(value) != required:
        raise fail("frame record fields do not match the correctness schema")
    if value["timing_mode"] != "correctness":
        raise fail("correctness frame requires timing_mode=correctness")
    if value["status"] not in {"success", "error"}:
        raise fail("status must be success or error")
    error = _mapping(value["error"], "error")
    _keys(error, {"code", "message"}, "error")
    if not isinstance(error["code"], str) or not isinstance(error["message"], str):
        raise fail("error code and message must be strings")
    if value["status"] == "success" and error["code"] != "none":
        raise fail("success status requires error.code=none")
    if value["status"] == "error" or error["code"] != "none":
        raise fail("error frame cannot enter correctness comparison")

    identities = []
    for name in ("dataset_id", "frame_id", "source_sha256"):
        item = value[name]
        if not isinstance(item, str) or not item:
            raise fail(f"{name} identity is missing")
        identities.append(item)
    if not HEX64.fullmatch(identities[2]):
        raise fail("source_sha256 must be 64 lowercase hex characters")
    _integer(value["sac_seed"], "sac_seed")

    counts_raw = _mapping(value["counts"], "counts")
    count_names = {"input", "cleaned", "roi", "voxel", "ground", "obstacle"}
    _keys(counts_raw, count_names, "counts")
    parsed_counts = {name: _integer(counts_raw[name], f"counts.{name}") for name in count_names}
    frame_counts = GroundFrameCounts(**parsed_counts)
    if not (frame_counts.input >= frame_counts.cleaned >= frame_counts.roi >= frame_counts.voxel):
        raise fail("counts must satisfy input >= cleaned >= roi >= voxel")
    if frame_counts.ground + frame_counts.obstacle != frame_counts.voxel:
        raise fail("ground and obstacle counts must partition voxel count")

    def source_ids(name: str) -> tuple[int, ...]:
        result = tuple(_integer(item, name) for item in _sequence(value[name], name))
        if len(set(result)) != len(result):
            raise fail(f"{name} contains duplicate source IDs")
        return result

    cleaned = source_ids("cleaned_source_point_ids")
    roi = source_ids("roi_source_point_ids")
    if len(cleaned) != parsed_counts["cleaned"] or len(roi) != parsed_counts["roi"]:
        raise fail("source ID arrays do not match counts")
    if not set(roi).issubset(cleaned):
        raise fail("ROI source IDs must be a subset of cleanup IDs")

    voxels: list[GroundVoxelProvenance] = []
    voxel_keys: set[tuple[int, int, int]] = set()
    contributor_ids: set[int] = set()
    for index, item in enumerate(_sequence(value["voxel_provenance"], "voxel_provenance")):
        voxel = _mapping(item, f"voxel_provenance[{index}]")
        _keys(voxel, {"voxel_key", "centroid_index", "contributors", "truth_semantic",
                      "truth_instance_ids"}, f"voxel_provenance[{index}]")
        key = _voxel_key(voxel["voxel_key"], "voxel_key")
        if key in voxel_keys:
            raise fail("voxel_provenance contains duplicate voxel_key")
        voxel_keys.add(key)
        contributors = tuple(_integer(source, "contributor")
                             for source in _sequence(voxel["contributors"], "contributors"))
        if not contributors or len(set(contributors)) != len(contributors):
            raise fail("contributors must be non-empty and duplicate-free")
        if contributor_ids.intersection(contributors):
            raise fail("source ID appears in more than one voxel")
        contributor_ids.update(contributors)
        semantic = voxel["truth_semantic"]
        if semantic not in {None, "ground", "obstacle", "ignore"}:
            raise fail("truth_semantic has an invalid status")
        raw_instance_ids = voxel["truth_instance_ids"]
        instance_ids = None if raw_instance_ids is None else tuple(
            _integer(instance, "truth instance ID", minimum=1)
            for instance in _sequence(raw_instance_ids, "truth_instance_ids"))
        if instance_ids is not None and len(set(instance_ids)) != len(instance_ids):
            raise fail("truth_instance_ids contains duplicates")
        voxels.append(GroundVoxelProvenance(
            key, _integer(voxel["centroid_index"], "centroid_index"), contributors,
            semantic, instance_ids))
    if len(voxels) != parsed_counts["voxel"] or contributor_ids != set(roi):
        raise fail("voxel provenance does not cover the ROI source IDs exactly")

    plane_values = tuple(_number(item, "plane coefficient")
                         for item in _sequence(value["plane_coefficients"], "plane_coefficients"))
    if len(plane_values) != 4:
        raise fail("plane must contain four coefficients")
    if math.sqrt(sum(coordinate * coordinate for coordinate in plane_values[:3])) == 0.0:
        raise fail("plane normal must be non-zero")

    masks: list[GroundMaskValue] = []
    mask_keys: set[tuple[int, int, int]] = set()
    for index, item in enumerate(_sequence(value["ground_mask"], "ground_mask")):
        mask = _mapping(item, f"ground_mask[{index}]")
        _keys(mask, {"voxel_key", "ground"}, f"ground_mask[{index}]")
        key = _voxel_key(mask["voxel_key"], "ground voxel_key")
        if key in mask_keys:
            raise fail("ground_mask contains duplicate voxel_key")
        if type(mask["ground"]) is not bool:
            raise fail("ground must be a boolean")
        mask_keys.add(key)
        masks.append(GroundMaskValue(key, mask["ground"]))
    if mask_keys != voxel_keys:
        raise fail("ground_mask and voxel provenance keys differ")
    ground_count = sum(item.ground for item in masks)
    if (ground_count != frame_counts.ground or
            len(masks) - ground_count != frame_counts.obstacle):
        raise fail("ground and obstacle counts do not match ground_mask")

    clusters: list[GroundClusterRecord] = []
    clustered_keys: set[tuple[int, int, int]] = set()
    mask_by_key = {item.key: item.ground for item in masks}
    for index, item in enumerate(_sequence(value["clusters"], "clusters")):
        cluster = _mapping(item, f"clusters[{index}]")
        _keys(cluster, {"members", "centroid"}, f"clusters[{index}]")
        members = tuple(_voxel_key(member, "cluster member")
                        for member in _sequence(cluster["members"], "members"))
        if not members or len(set(members)) != len(members):
            raise fail("cluster members must be non-empty and duplicate-free")
        if any(member not in voxel_keys or mask_by_key[member] for member in members):
            raise fail("cluster member must refer to an obstacle voxel")
        if clustered_keys.intersection(members):
            raise fail("cluster member appears in more than one cluster")
        clustered_keys.update(members)
        centroid = tuple(_number(item, "cluster centroid")
                         for item in _sequence(cluster["centroid"], "centroid"))
        if len(centroid) != 3:
            raise fail("cluster centroid must contain three coordinates")
        clusters.append(GroundClusterRecord(members, centroid))  # type: ignore[arg-type]

    quality = _mapping(value["quality"], "quality")
    _keys(quality, {"status", "required_failure", "errors", "semantic", "instance"}, "quality")
    quality_status = _enum(quality["status"], {"passed", "not_available", "failed"}, "quality.status")
    if quality_status == "failed":
        raise fail("failed quality cannot enter correctness comparison")
    if type(quality["required_failure"]) is not bool:
        raise fail("quality.required_failure must be boolean")
    if quality["required_failure"] and quality_status != "failed":
        raise fail("required quality failure requires failed status")
    errors_value = _sequence(quality["errors"], "quality.errors")
    if any(not isinstance(item, str) for item in errors_value):
        raise fail("quality.errors must contain strings")
    quality_errors = tuple(errors_value)
    semantic_quality = _parse_semantic_quality(quality["semantic"])
    instance_quality = _parse_instance_quality(quality["instance"])
    statuses = (semantic_quality.status, instance_quality.status)
    expected_status = ("failed" if "failed" in statuses else
                       "passed" if "available" in statuses else "not_available")
    if quality_status != expected_status:
        raise fail("quality status is inconsistent with metric statuses")
    if bool(quality_errors) != (quality_status == "failed"):
        raise fail("quality.errors is inconsistent with quality status")
    if semantic_quality.truth_present and any(voxel.truth_semantic is None for voxel in voxels):
        raise fail("present semantic truth requires voxel aggregates")
    if not semantic_quality.truth_present and any(voxel.truth_semantic is not None for voxel in voxels):
        raise fail("missing semantic voxel truth must be null")
    if instance_quality.truth_present and any(voxel.truth_instance_ids is None for voxel in voxels):
        raise fail("present instance truth requires voxel aggregates")
    if not instance_quality.truth_present and any(voxel.truth_instance_ids is not None for voxel in voxels):
        raise fail("missing instance voxel truth must be null")
    for name, quality_record in (("semantic", semantic_quality), ("instance", instance_quality)):
        if (quality_record.eligible_denominator is not None and
                quality_record.eligible_denominator > frame_counts.input):
            raise fail(f"{name} eligible denominator exceeds input count")
        if (quality_record.labeled_numerator is not None and
                quality_record.labeled_numerator > frame_counts.roi):
            raise fail(f"{name} labeled numerator exceeds ROI count")
    if semantic_quality.status == "available":
        ground = semantic_quality.ground
        obstacle = semantic_quality.obstacle
        assert ground.tp is not None and ground.fp is not None and ground.fn is not None
        assert obstacle.tp is not None and obstacle.fp is not None
        assert obstacle.fn is not None and semantic_quality.labeled_numerator is not None
        if (ground.fp != obstacle.fn or ground.fn != obstacle.fp or
                ground.tp + ground.fp + ground.fn + obstacle.tp !=
                semantic_quality.labeled_numerator):
            raise fail("semantic confusion matrices are inconsistent")

    stage = _mapping(value["stage_ms"], "stage_ms")
    stage_required = {"finite_cleanup_ms", "roi_ms", "voxel_grid_ms", "sac_ms",
                      "ground_removal_ms", "clustering_ms", "normalization_ms"}
    actual_stage = set(stage)
    if actual_stage != stage_required:
        raise fail("stage_ms fields do not match the correctness schema")
    for name, number in stage.items():
        if _number(number, name) < 0.0:
            raise fail(f"{name} must be non-negative")
    for name in ("compute_only_ms", "serialization_ms", "full_e2e_ms"):
        if _number(value[name], name) < 0.0:
            raise fail(f"{name} must be non-negative")
    return GroundFrameRecord(
        identities[0], identities[1], identities[2], frame_counts, cleaned, roi,
        tuple(voxels), plane_values, tuple(masks), tuple(clusters),
        quality_status, quality["required_failure"], quality_errors,
        semantic_quality, instance_quality, run_id=run_id, case=case,
    )


def load_strict_jsonl(path: Path) -> list[dict[str, Any]]:
    """读取严格 UTF-8 JSONL；每个非空行必须是无重复 key 的有限对象。"""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise fail(f"cannot read JSONL {path}: {error}") from error
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise fail(f"JSONL line {line_number} is empty")
        try:
            value = json.loads(line, object_pairs_hook=_unique_json_object,
                               parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as error:
            raise fail(f"JSONL line {line_number} is invalid: {error}") from error
        if not isinstance(value, dict):
            raise fail(f"JSONL line {line_number} must be an object")
        reject_non_finite(value, f"line[{line_number}]")
        records.append(value)
    if not records:
        raise fail("JSONL must contain at least one object")
    return records
