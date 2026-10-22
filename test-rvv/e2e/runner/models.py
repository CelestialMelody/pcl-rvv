"""配置解析层共享的不可变数据合同。配置映射在构造 ``ResolvedConfig`` 时递归冻结。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from pathlib import Path
import json
import math
import re
from typing import Any, Mapping

import yaml


class RunMode(str, Enum):
    LOCAL = "local"
    QEMU = "qemu"


@dataclass(frozen=True)
class FrameExecutionRecord:
    dataset_id: str
    frame_id: str
    source_sha256: str
    argv: tuple[str, ...]
    stdout: str
    stderr: str
    parsed_json: Mapping[str, Any] | None
    exit_code: int | None
    cause_exit_code: int | None
    timed_out: bool
    started_at_utc: str
    finished_at_utc: str
    wall_clock_ms: float
    failure_category: str | None
    failure_reason: str | None

    def __post_init__(self) -> None:
        if self.exit_code == 5 and self.cause_exit_code is None:
            raise ValueError("non-zero cause_exit_code is required for external failure")
        if self.exit_code is None and self.cause_exit_code is not None:
            raise ValueError("exit_code and cause_exit_code must both be absent or present")
        if self.exit_code not in {None, 0, 5}:
            raise ValueError("project success or external failure exit_code is required")
        if self.exit_code is not None and self.exit_code == 0 and self.cause_exit_code != 0:
            raise ValueError("successful exit must have cause_exit_code 0")
        if self.exit_code not in {None, 0} and self.cause_exit_code in {None, 0}:
            raise ValueError("non-zero cause_exit_code is required for failed exit")

    @property
    def success(self) -> bool:
        return self.exit_code == 0 and self.cause_exit_code == 0 and not self.timed_out and self.failure_category is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id, "frame_id": self.frame_id,
            "source_sha256": self.source_sha256, "argv": list(self.argv),
            "stdout": self.stdout, "stderr": self.stderr,
            "parsed_json": self.parsed_json, "exit_code": self.exit_code,
            "cause_exit_code": self.cause_exit_code, "timed_out": self.timed_out,
            "started_at_utc": self.started_at_utc, "finished_at_utc": self.finished_at_utc,
            "wall_clock_ms": self.wall_clock_ms,
            "failure_category": self.failure_category, "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    run_directory: str
    manifest_path: str
    app_id: str
    binary_path: str
    mode: RunMode
    evidence_role: str
    started_at_utc: str
    finished_at_utc: str
    frames: tuple[FrameExecutionRecord, ...]
    success: bool
    failure_category: str | None
    failure_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 3,
            "run_id": self.run_id,
            "run_directory": self.run_directory,
            "manifest_path": self.manifest_path,
            "app_id": self.app_id,
            "binary_path": self.binary_path,
            "mode": self.mode.value,
            "evidence_role": self.evidence_role,
            "started_at_utc": self.started_at_utc,
            "finished_at_utc": self.finished_at_utc,
            "frames": [frame.to_dict() for frame in self.frames],
            "success": self.success,
            "failure_category": self.failure_category,
            "failure_reason": self.failure_reason,
        }



class TruthAvailability(str, Enum):
    """真值字段在一个数据集中的可用程度。"""

    REQUIRED = "required"
    OPTIONAL = "optional"
    PARTIAL = "partial"
    ABSENT = "absent"


@dataclass(frozen=True)
class TruthCapability:
    """分别描述语义真值和实例真值的能力。"""

    semantic: TruthAvailability
    instance: TruthAvailability

    def to_dict(self) -> dict[str, str]:
        return {
            "semantic": self.semantic.value,
            "instance": self.instance.value,
        }

def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value

def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    return value

@dataclass(frozen=True)
class ResolvedConfig:
    """一次运行中已经展开引用和默认值的配置。"""

    experiment: Mapping[str, Any]
    dataset: Mapping[str, Any]
    build: Mapping[str, Any]
    board: Mapping[str, Any] | None
    truth: TruthCapability
    input_manifest_sha256: str
    config_sha256: str
    declared_environment_variables: tuple[str, ...] = field(default_factory=tuple)
    app_id: str = "lidar_ground_cluster"
    schema_sha256: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "experiment", _freeze(self.experiment))
        object.__setattr__(self, "dataset", _freeze(self.dataset))
        object.__setattr__(self, "build", _freeze(self.build))
        if self.board is not None:
            object.__setattr__(self, "board", _freeze(self.board))
        object.__setattr__(
            self,
            "declared_environment_variables",
            tuple(sorted(set(self.declared_environment_variables))),
        )
        object.__setattr__(self, "schema_sha256", MappingProxyType(dict(self.schema_sha256)))

    def to_dict(self) -> dict[str, Any]:
        """返回可安全序列化且不会反向修改模型的普通容器。"""

        return {
            "experiment": _thaw(self.experiment),
            "dataset": _thaw(self.dataset),
            "build": _thaw(self.build),
            "board": _thaw(self.board),
            "truth": self.truth.to_dict(),
            "input_manifest_sha256": self.input_manifest_sha256,
            "config_sha256": self.config_sha256,
            "declared_environment_variables": list(
                self.declared_environment_variables
            ),
            "app_id": self.app_id,
            "schema_sha256": dict(self.schema_sha256),
        }

VoxelKey = tuple[int, int, int]


def _integer(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value

def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result

def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return value


def _sequence(value: Any, name: str) -> list[Any] | tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be an array")
    return value


def _keys(value: Mapping[str, Any], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{name} fields do not match the correctness schema")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON number is forbidden: {value}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _strict_single_jsonl_bytes(data: bytes, name: str) -> Mapping[str, Any]:
    """从同一不可变字节解析一条严格 UTF-8 JSONL。"""

    if not isinstance(data, bytes) or not data.endswith(b"\n"):
        raise ValueError(f"{name} must be newline terminated bytes")
    if data.count(b"\n") != 1 or not data[:-1]:
        raise ValueError(f"{name} must contain exactly one non-empty record")
    try:
        raw = json.loads(
            data.decode("utf-8"), parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{name} is not strict UTF-8 JSONL: {error}") from error
    return _mapping(raw, name)


def _voxel_key(value: Any, name: str) -> VoxelKey:
    values = _sequence(value, name)
    if len(values) != 3:
        raise ValueError(f"{name} must contain three integers")
    return tuple(_integer(item, name, minimum=-(2**31)) for item in values)  # type: ignore[return-value]


@dataclass(frozen=True)
class VoxelProvenanceRecord:
    key: VoxelKey
    centroid_index: int
    contributors: tuple[int, ...]
    truth_semantic: str | None
    truth_instance_ids: tuple[int, ...] | None


@dataclass(frozen=True)
class GroundMaskValue:
    key: VoxelKey
    ground: bool


@dataclass(frozen=True)
class ClusterRecord:
    members: tuple[VoxelKey, ...]
    centroid: tuple[float, float, float]


_CAPABILITIES = {"required", "optional", "partial", "absent"}
_METRIC_STATUSES = {"available", "not_available", "failed"}
_FIXED_6_DECIMAL_ABS_TOLERANCE = 5.1e-7


def _nullable_integer(value: Any, name: str) -> int | None:
    return None if value is None else _integer(value, name)


def _nullable_number(value: Any, name: str, *, unit_interval: bool = False) -> float | None:
    if value is None:
        return None
    result = _number(value, name)
    if unit_interval and not 0.0 <= result <= 1.0:
        raise ValueError(f"{name} must be within [0, 1]")
    return result


def _enum(value: Any, choices: set[str], name: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{name} is invalid")
    return value


def _check_serialized_ratio(
    actual: float | None, numerator: int, denominator: int, name: str
) -> None:
    expected = None if denominator == 0 else numerator / denominator
    if expected is None:
        if actual is not None:
            raise ValueError(f"{name} must be null when its denominator is zero")
        return
    if actual is None:
        raise ValueError(f"{name} must be numeric when its denominator is non-zero")
    if not math.isclose(actual, expected, rel_tol=0.0,
                        abs_tol=_FIXED_6_DECIMAL_ABS_TOLERANCE):
        raise ValueError(f"{name} does not match its numerator and denominator")


@dataclass(frozen=True)
class FrameCounts:
    input: int
    cleaned: int
    roi: int
    voxel: int
    ground: int
    obstacle: int

    def to_dict(self) -> dict[str, int]:
        return {
            "input": self.input,
            "cleaned": self.cleaned,
            "roi": self.roi,
            "voxel": self.voxel,
            "ground": self.ground,
            "obstacle": self.obstacle,
        }


@dataclass(frozen=True)
class BinaryQualityMetrics:
    tp: int | None
    fp: int | None
    fn: int | None
    precision: float | None
    recall: float | None
    f1: float | None

    @classmethod
    def from_mapping(cls, raw: Any, name: str, *, available: bool) -> "BinaryQualityMetrics":
        value = _mapping(raw, name)
        _keys(value, {"tp", "fp", "fn", "precision", "recall", "f1"}, name)
        parsed = cls(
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
            raise ValueError(f"{name} available counts must be numeric")
        if not available and any(item is not None for item in counts + rates):
            raise ValueError(f"{name} unavailable metrics must be null")
        if available:
            assert parsed.tp is not None and parsed.fp is not None and parsed.fn is not None
            _check_serialized_ratio(parsed.precision, parsed.tp,
                                    parsed.tp + parsed.fp, f"{name}.precision")
            _check_serialized_ratio(parsed.recall, parsed.tp,
                                    parsed.tp + parsed.fn, f"{name}.recall")
            _check_serialized_ratio(parsed.f1, 2 * parsed.tp,
                                    2 * parsed.tp + parsed.fp + parsed.fn,
                                    f"{name}.f1")
        return parsed


@dataclass(frozen=True)
class SemanticQualityRecord:
    capability: str
    status: str
    truth_present: bool
    labeled_numerator: int | None
    eligible_denominator: int | None
    coverage: float | None
    ground: BinaryQualityMetrics
    obstacle: BinaryQualityMetrics

    @classmethod
    def from_mapping(cls, raw: Any) -> "SemanticQualityRecord":
        value = _mapping(raw, "quality.semantic")
        _keys(value, {"capability", "status", "truth_present", "labeled_numerator",
                      "eligible_denominator", "coverage", "ground", "obstacle"},
              "quality.semantic")
        capability = _enum(value["capability"], _CAPABILITIES,
                           "quality.semantic.capability")
        status = _enum(value["status"], _METRIC_STATUSES,
                       "quality.semantic.status")
        if type(value["truth_present"]) is not bool:
            raise ValueError("quality.semantic.truth_present must be boolean")
        truth_present = value["truth_present"]
        available = status == "available"
        numerator = _nullable_integer(value["labeled_numerator"],
                                      "quality.semantic.labeled_numerator")
        denominator = _nullable_integer(value["eligible_denominator"],
                                        "quality.semantic.eligible_denominator")
        coverage = _nullable_number(value["coverage"], "quality.semantic.coverage",
                                    unit_interval=True)
        if available and (numerator is None or denominator is None or coverage is None):
            raise ValueError("available semantic quality requires numeric coverage fields")
        if not available and any(item is not None for item in
                                 (numerator, denominator, coverage)):
            raise ValueError("unavailable semantic quality fields must be null")
        if numerator is not None and denominator is not None and numerator > denominator:
            raise ValueError("semantic labeled numerator exceeds eligible denominator")
        if available:
            assert numerator is not None and denominator is not None
            _check_serialized_ratio(coverage, numerator, denominator,
                                    "quality.semantic.coverage")
        if capability == "absent" and status != "not_available":
            raise ValueError("absent semantic capability must be not_available")
        if capability == "absent" and truth_present:
            raise ValueError("absent semantic capability forbids truth presence")
        if capability == "required" and not truth_present:
            raise ValueError("required semantic capability requires truth presence")
        if available and not truth_present:
            raise ValueError("available semantic quality requires truth presence")
        if not truth_present and status != "not_available":
            raise ValueError("missing semantic truth must be not_available")
        return cls(
            capability, status, truth_present, numerator, denominator, coverage,
            BinaryQualityMetrics.from_mapping(value["ground"], "quality.semantic.ground",
                                              available=available),
            BinaryQualityMetrics.from_mapping(value["obstacle"], "quality.semantic.obstacle",
                                              available=available),
        )


@dataclass(frozen=True)
class InstanceQualityRecord:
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

    @classmethod
    def from_mapping(cls, raw: Any) -> "InstanceQualityRecord":
        value = _mapping(raw, "quality.instance")
        names = {
            "capability", "status", "truth_present", "labeled_numerator",
            "eligible_denominator",
            "coverage", "truth_instance_count", "predicted_instance_count",
            "matched_instance_count", "matching_rate", "false_merges",
            "false_splits", "matched_centroid_error_m", "matched_size_error_points",
        }
        _keys(value, names, "quality.instance")
        capability = _enum(value["capability"], _CAPABILITIES,
                           "quality.instance.capability")
        status = _enum(value["status"], _METRIC_STATUSES,
                       "quality.instance.status")
        if type(value["truth_present"]) is not bool:
            raise ValueError("quality.instance.truth_present must be boolean")
        truth_present = value["truth_present"]
        available = status == "available"
        integers = {
            name: _nullable_integer(value[name], f"quality.instance.{name}")
            for name in ("labeled_numerator", "eligible_denominator",
                         "truth_instance_count", "predicted_instance_count",
                         "matched_instance_count", "false_merges", "false_splits")
        }
        numbers = {
            "coverage": _nullable_number(value["coverage"], "quality.instance.coverage",
                                         unit_interval=True),
            "matching_rate": _nullable_number(value["matching_rate"],
                                              "quality.instance.matching_rate",
                                              unit_interval=True),
            "matched_centroid_error_m": _nullable_number(
                value["matched_centroid_error_m"],
                "quality.instance.matched_centroid_error_m"),
            "matched_size_error_points": _nullable_number(
                value["matched_size_error_points"],
                "quality.instance.matched_size_error_points"),
        }
        if available:
            required = tuple(integers.values()) + (
                numbers["coverage"], numbers["matching_rate"])
            if any(item is None for item in required):
                raise ValueError("available instance quality requires numeric fields")
        elif any(item is not None for item in tuple(integers.values()) + tuple(numbers.values())):
            raise ValueError("unavailable instance quality fields must be null")
        numerator = integers["labeled_numerator"]
        denominator = integers["eligible_denominator"]
        if numerator is not None and denominator is not None and numerator > denominator:
            raise ValueError("instance labeled numerator exceeds eligible denominator")
        matched = integers["matched_instance_count"]
        truth_count = integers["truth_instance_count"]
        predicted_count = integers["predicted_instance_count"]
        if matched is not None and (matched > truth_count or matched > predicted_count):
            raise ValueError("matched instance count exceeds truth or predicted count")
        if numbers["matched_centroid_error_m"] is not None and numbers["matched_centroid_error_m"] < 0:
            raise ValueError("matched centroid error must be non-negative")
        if numbers["matched_size_error_points"] is not None and numbers["matched_size_error_points"] < 0:
            raise ValueError("matched size error must be non-negative")
        if available:
            assert numerator is not None and denominator is not None
            assert matched is not None and truth_count is not None
            _check_serialized_ratio(numbers["coverage"], numerator, denominator,
                                    "quality.instance.coverage")
            _check_serialized_ratio(numbers["matching_rate"], matched, truth_count,
                                    "quality.instance.matching_rate")
            errors = (numbers["matched_centroid_error_m"],
                      numbers["matched_size_error_points"])
            if matched == 0 and any(item is not None for item in errors):
                raise ValueError("instance match errors must be null when matched count is zero")
            if matched != 0 and any(item is None for item in errors):
                raise ValueError("instance match errors must be numeric when matched count is non-zero")
        if capability == "absent" and status != "not_available":
            raise ValueError("absent instance capability must be not_available")
        if capability == "absent" and truth_present:
            raise ValueError("absent instance capability forbids truth presence")
        if capability == "required" and not truth_present:
            raise ValueError("required instance capability requires truth presence")
        if available and not truth_present:
            raise ValueError("available instance quality requires truth presence")
        if not truth_present and status != "not_available":
            raise ValueError("missing instance truth must be not_available")
        return cls(capability, status, truth_present, **integers, **numbers)


@dataclass(frozen=True)
class FrameRecord:
    """严格解析后可用于 A/B 比较的一帧 correctness 输出。"""

    dataset_id: str
    frame_id: str
    source_sha256: str
    counts: FrameCounts
    cleaned_source_point_ids: tuple[int, ...]
    roi_source_point_ids: tuple[int, ...]
    voxel_provenance: tuple[VoxelProvenanceRecord, ...]
    plane_coefficients: tuple[float, float, float, float]
    ground_mask: tuple[GroundMaskValue, ...]
    clusters: tuple[ClusterRecord, ...]
    quality_status: str
    quality_required_failure: bool
    quality_errors: tuple[str, ...]
    semantic_quality: SemanticQualityRecord
    instance_quality: InstanceQualityRecord
    run_id: str = "unknown"
    case: str = "unknown"

    @classmethod
    def from_mapping(
        cls, raw: Mapping[str, Any], *, run_id: str = "unknown", case: str = "unknown"
    ) -> "FrameRecord":
        value = _mapping(raw, "frame record")
        required = {
            "status", "error", "dataset_id", "frame_id", "source_sha256",
            "sac_seed", "timing_mode", "counts", "cleaned_source_point_ids",
            "roi_source_point_ids", "voxel_provenance", "plane_coefficients",
            "ground_mask", "clusters", "quality", "stage_ms",
            "compute_only_ms", "serialization_ms", "full_e2e_ms",
        }
        _keys(value, required, "frame record")
        if value["timing_mode"] != "correctness":
            raise ValueError("correctness frame requires timing_mode=correctness")
        if value["status"] not in {"success", "error"}:
            raise ValueError("status must be success or error")
        error = _mapping(value["error"], "error")
        _keys(error, {"code", "message"}, "error")
        if not isinstance(error["code"], str) or not isinstance(error["message"], str):
            raise ValueError("error code and message must be strings")
        if value["status"] == "success" and error["code"] != "none":
            raise ValueError("success status requires error.code=none")
        if value["status"] == "error" or error["code"] != "none":
            raise ValueError("error frame cannot enter correctness comparison")

        identities = []
        for name in ("dataset_id", "frame_id", "source_sha256"):
            item = value[name]
            if not isinstance(item, str) or not item:
                raise ValueError(f"{name} identity is missing")
            identities.append(item)
        if not re.fullmatch(r"[0-9a-f]{64}", identities[2]):
            raise ValueError("source_sha256 must be 64 lowercase hex characters")
        _integer(value["sac_seed"], "sac_seed")

        counts = _mapping(value["counts"], "counts")
        count_names = {"input", "cleaned", "roi", "voxel", "ground", "obstacle"}
        _keys(counts, count_names, "counts")
        parsed_counts = {name: _integer(counts[name], f"counts.{name}")
                         for name in count_names}
        frame_counts = FrameCounts(**parsed_counts)
        if not (frame_counts.input >= frame_counts.cleaned >= frame_counts.roi >=
                frame_counts.voxel):
            raise ValueError("counts must satisfy input >= cleaned >= roi >= voxel")
        if frame_counts.ground + frame_counts.obstacle != frame_counts.voxel:
            raise ValueError("ground and obstacle counts must partition voxel count")

        def source_ids(name: str) -> tuple[int, ...]:
            result = tuple(_integer(item, name) for item in _sequence(value[name], name))
            if len(set(result)) != len(result):
                raise ValueError(f"{name} contains duplicate source IDs")
            return result

        cleaned = source_ids("cleaned_source_point_ids")
        roi = source_ids("roi_source_point_ids")
        if len(cleaned) != parsed_counts["cleaned"] or len(roi) != parsed_counts["roi"]:
            raise ValueError("source ID arrays do not match counts")
        if not set(roi).issubset(cleaned):
            raise ValueError("ROI source IDs must be a subset of cleanup IDs")

        voxels: list[VoxelProvenanceRecord] = []
        voxel_keys: set[VoxelKey] = set()
        contributor_ids: set[int] = set()
        for index, item in enumerate(_sequence(value["voxel_provenance"], "voxel_provenance")):
            voxel = _mapping(item, f"voxel_provenance[{index}]")
            _keys(voxel, {"voxel_key", "centroid_index", "contributors",
                          "truth_semantic", "truth_instance_ids"},
                  f"voxel_provenance[{index}]")
            key = _voxel_key(voxel["voxel_key"], "voxel_key")
            if key in voxel_keys:
                raise ValueError("voxel_provenance contains duplicate voxel_key")
            voxel_keys.add(key)
            contributors = tuple(_integer(source, "contributor")
                                 for source in _sequence(voxel["contributors"], "contributors"))
            if not contributors or len(set(contributors)) != len(contributors):
                raise ValueError("contributors must be non-empty and duplicate-free")
            if contributor_ids.intersection(contributors):
                raise ValueError("source ID appears in more than one voxel")
            contributor_ids.update(contributors)
            semantic = voxel["truth_semantic"]
            if semantic not in {None, "ground", "obstacle", "ignore"}:
                raise ValueError("truth_semantic has an invalid status")
            raw_instance_ids = voxel["truth_instance_ids"]
            instance_ids = None if raw_instance_ids is None else tuple(
                _integer(instance, "truth instance ID", minimum=1)
                for instance in _sequence(raw_instance_ids, "truth_instance_ids"))
            if instance_ids is not None and len(set(instance_ids)) != len(instance_ids):
                raise ValueError("truth_instance_ids contains duplicates")
            voxels.append(VoxelProvenanceRecord(
                key, _integer(voxel["centroid_index"], "centroid_index"),
                contributors, semantic, instance_ids))
        if len(voxels) != parsed_counts["voxel"] or contributor_ids != set(roi):
            raise ValueError("voxel provenance does not cover the ROI source IDs exactly")

        plane_values = tuple(_number(item, "plane coefficient")
                             for item in _sequence(value["plane_coefficients"],
                                                   "plane_coefficients"))
        if len(plane_values) != 4:
            raise ValueError("plane must contain four coefficients")
        if math.sqrt(sum(coordinate * coordinate for coordinate in plane_values[:3])) == 0.0:
            raise ValueError("plane normal must be non-zero")

        masks: list[GroundMaskValue] = []
        mask_keys: set[VoxelKey] = set()
        for index, item in enumerate(_sequence(value["ground_mask"], "ground_mask")):
            mask = _mapping(item, f"ground_mask[{index}]")
            _keys(mask, {"voxel_key", "ground"}, f"ground_mask[{index}]")
            key = _voxel_key(mask["voxel_key"], "ground voxel_key")
            if key in mask_keys:
                raise ValueError("ground_mask contains duplicate voxel_key")
            if type(mask["ground"]) is not bool:
                raise ValueError("ground must be a boolean")
            mask_keys.add(key)
            masks.append(GroundMaskValue(key, mask["ground"]))
        if mask_keys != voxel_keys:
            raise ValueError("ground_mask and voxel provenance keys differ")
        ground_count = sum(item.ground for item in masks)
        if (ground_count != frame_counts.ground or
                len(masks) - ground_count != frame_counts.obstacle):
            raise ValueError("ground and obstacle counts do not match ground_mask")

        clusters: list[ClusterRecord] = []
        clustered_keys: set[VoxelKey] = set()
        mask_by_key = {item.key: item.ground for item in masks}
        for index, item in enumerate(_sequence(value["clusters"], "clusters")):
            cluster = _mapping(item, f"clusters[{index}]")
            _keys(cluster, {"members", "centroid"}, f"clusters[{index}]")
            members = tuple(_voxel_key(member, "cluster member")
                            for member in _sequence(cluster["members"], "members"))
            if not members or len(set(members)) != len(members):
                raise ValueError("cluster members must be non-empty and duplicate-free")
            if any(member not in voxel_keys or mask_by_key[member] for member in members):
                raise ValueError("cluster member must refer to an obstacle voxel")
            if clustered_keys.intersection(members):
                raise ValueError("cluster member appears in more than one cluster")
            clustered_keys.update(members)
            centroid = tuple(_number(item, "cluster centroid")
                             for item in _sequence(cluster["centroid"], "centroid"))
            if len(centroid) != 3:
                raise ValueError("cluster centroid must contain three coordinates")
            clusters.append(ClusterRecord(members, centroid))  # type: ignore[arg-type]

        quality = _mapping(value["quality"], "quality")
        _keys(quality, {"status", "required_failure", "errors", "semantic", "instance"},
              "quality")
        quality_status = _enum(quality["status"], {"passed", "not_available", "failed"},
                               "quality.status")
        if quality_status == "failed":
            raise ValueError("failed quality cannot enter correctness comparison")
        if type(quality["required_failure"]) is not bool:
            raise ValueError("quality.required_failure must be boolean")
        if quality["required_failure"] and quality_status != "failed":
            raise ValueError("required quality failure requires failed status")
        errors_value = _sequence(quality["errors"], "quality.errors")
        if any(not isinstance(item, str) for item in errors_value):
            raise ValueError("quality.errors must contain strings")
        quality_errors = tuple(errors_value)
        semantic_quality = SemanticQualityRecord.from_mapping(quality["semantic"])
        instance_quality = InstanceQualityRecord.from_mapping(quality["instance"])
        statuses = (semantic_quality.status, instance_quality.status)
        expected_status = ("failed" if "failed" in statuses else
                           "passed" if "available" in statuses else "not_available")
        if quality_status != expected_status:
            raise ValueError("quality status is inconsistent with metric statuses")
        if bool(quality_errors) != (quality_status == "failed"):
            raise ValueError("quality.errors is inconsistent with quality status")
        if semantic_quality.truth_present and any(
                voxel.truth_semantic is None for voxel in voxels):
            raise ValueError("present semantic truth requires voxel aggregates")
        if not semantic_quality.truth_present and any(
                voxel.truth_semantic is not None for voxel in voxels):
            raise ValueError("missing semantic voxel truth must be null")
        if instance_quality.truth_present and any(
                voxel.truth_instance_ids is None for voxel in voxels):
            raise ValueError("present instance truth requires voxel aggregates")
        if not instance_quality.truth_present and any(
                voxel.truth_instance_ids is not None for voxel in voxels):
            raise ValueError("missing instance voxel truth must be null")
        for name, quality_record in (("semantic", semantic_quality),
                                     ("instance", instance_quality)):
            if (quality_record.eligible_denominator is not None and
                    quality_record.eligible_denominator > frame_counts.input):
                raise ValueError(f"{name} eligible denominator exceeds input count")
            if (quality_record.labeled_numerator is not None and
                    quality_record.labeled_numerator > frame_counts.roi):
                raise ValueError(f"{name} labeled numerator exceeds ROI count")
        if semantic_quality.status == "available":
            ground = semantic_quality.ground
            obstacle = semantic_quality.obstacle
            assert ground.tp is not None and ground.fp is not None and ground.fn is not None
            assert obstacle.tp is not None and obstacle.fp is not None
            assert obstacle.fn is not None and semantic_quality.labeled_numerator is not None
            if (ground.fp != obstacle.fn or ground.fn != obstacle.fp or
                    ground.tp + ground.fp + ground.fn + obstacle.tp !=
                    semantic_quality.labeled_numerator):
                raise ValueError("semantic confusion matrices are inconsistent")

        stage = _mapping(value["stage_ms"], "stage_ms")
        stage_required = {"finite_cleanup_ms", "roi_ms", "voxel_grid_ms", "sac_ms",
                          "ground_removal_ms", "clustering_ms", "normalization_ms"}
        if set(stage) != stage_required:
            raise ValueError("stage_ms fields do not match the correctness schema")
        for name, number in stage.items():
            if _number(number, name) < 0.0:
                raise ValueError(f"{name} must be non-negative")
        for name in ("compute_only_ms", "serialization_ms", "full_e2e_ms"):
            if _number(value[name], name) < 0.0:
                raise ValueError(f"{name} must be non-negative")
        return cls(
            identities[0], identities[1], identities[2], frame_counts, cleaned, roi,
            tuple(voxels), plane_values, tuple(masks), tuple(clusters),
            quality_status, quality["required_failure"], quality_errors,
            semantic_quality, instance_quality, run_id=run_id, case=case,
        )  # type: ignore[arg-type]

    @classmethod
    def from_jsonl_bytes(
        cls, data: bytes, *, run_id: str = "unknown", case: str = "unknown",
    ) -> "FrameRecord":
        return cls.from_mapping(
            _strict_single_jsonl_bytes(data, "correctness frame record"),
            run_id=run_id, case=case,
        )


@dataclass(frozen=True)
class Thresholds:
    ground_jaccard_min: float = 0.999
    plane_angle_max_rad: float = 1.0e-4
    plane_offset_max_m: float = 1.0e-3
    cluster_count_delta_max: int = 1
    cluster_iou_min: float = 0.99
    centroid_error_max_m: float = 1.0e-3

    def __post_init__(self) -> None:
        values = (self.ground_jaccard_min, self.plane_angle_max_rad,
                  self.plane_offset_max_m, self.cluster_iou_min,
                  self.centroid_error_max_m)
        if any(isinstance(value, bool) or not math.isfinite(float(value)) for value in values):
            raise ValueError("thresholds must be finite numbers")
        if not 0.0 <= self.ground_jaccard_min <= 1.0 or not 0.0 <= self.cluster_iou_min <= 1.0:
            raise ValueError("Jaccard and IoU thresholds must be within [0, 1]")
        if self.plane_angle_max_rad < 0 or self.plane_offset_max_m < 0 or self.centroid_error_max_m < 0:
            raise ValueError("error thresholds must be non-negative")
        _integer(self.cluster_count_delta_max, "cluster_count_delta_max")

    @classmethod
    def from_experiment(cls, path: Path) -> "Thresholds":
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        correctness = _mapping(_mapping(raw, "experiment").get("correctness"), "correctness")
        _keys(correctness, {
            "ground_jaccard_min", "plane_angle_max_rad", "plane_offset_max_m",
            "cluster_count_delta_max", "cluster_iou_min", "centroid_error_max_m",
        }, "correctness")
        return cls(**correctness)


@dataclass(frozen=True)
class GateResult:
    name: str
    domain: str
    observed: Any
    threshold: Any
    relation: str
    passed: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "domain": self.domain,
            "observed": _thaw(self.observed), "threshold": _thaw(self.threshold),
            "relation": self.relation, "pass": self.passed, "reason": self.reason,
        }


@dataclass(frozen=True)
class CorrectnessReport:
    dataset_id: str
    frame_id: str
    baseline_run_id: str
    candidate_run_id: str
    case: str
    gates: tuple[GateResult, ...]
    correctness_pass: bool
    quality_status: str
    eligible_for_performance: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id, "frame_id": self.frame_id,
            "baseline_run_id": self.baseline_run_id,
            "candidate_run_id": self.candidate_run_id, "case": self.case,
            "gates": [gate.to_dict() for gate in self.gates],
            "correctness_pass": self.correctness_pass,
            "quality_status": self.quality_status,
            "eligible_for_performance": self.eligible_for_performance,
        }
