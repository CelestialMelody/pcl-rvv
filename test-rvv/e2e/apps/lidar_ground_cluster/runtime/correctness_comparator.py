"""GroundCluster correctness comparator。

本文件做什么：比较两条 GroundCluster payload 记录，产出门禁（gate）列表与整体正确性判定，承接原
``runner/correctness.py::compare_frame_records`` 及 Ground 专属 quality/cluster helpers 的行为。

本文件是该应用 correctness 判定的 app-local 真相源，不导入 ``runner``；共享层只消费它返回的
比较结果并构造共享 ``CorrectnessReport``。

证据边界：只证明比较判定逻辑；不调用 PCL，不证明 RVV 命中或性能。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from .contract_primitives import fail
from .output_parsing import (
    GroundClusterRecord,
    GroundFrameRecord,
    GroundThresholds,
)

# --------------------------------------------------------------------------------------
# 职责 4：correctness comparator
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GroundGate:
    name: str
    domain: str
    observed: Any
    threshold: Any
    relation: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class GroundComparison:
    """comparator 的 app-local 结果；由 wrapper 转成共享 ``CorrectnessReport``。"""

    dataset_id: str
    frame_id: str
    baseline_run_id: str
    candidate_run_id: str
    case: str
    gates: tuple[GroundGate, ...]
    correctness_pass: bool
    quality_status: str
    eligible_for_performance: bool


def _gate(name: str, domain: str, observed: Any, threshold: Any,
          relation: str, passed: bool, reason: str = "") -> GroundGate:
    return GroundGate(name, domain, observed, threshold, relation, passed,
                      reason if reason else ("passed" if passed else "threshold failed"))


def _canonical_plane(coefficients: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    direction_near_zero = 1.0e-12
    norm = math.sqrt(sum(value * value for value in coefficients[:3]))
    if not math.isfinite(norm) or norm == 0.0:
        raise fail("plane normal must be finite and non-zero")
    plane = tuple(value / norm for value in coefficients)
    for index in (2, 1, 0):
        value = plane[index]
        if abs(value) > direction_near_zero:
            if value < 0.0:
                plane = tuple(-item for item in plane)
            break
    return plane  # type: ignore[return-value]


def _jaccard(lhs: set[Any], rhs: set[Any]) -> float:
    union = lhs | rhs
    return 1.0 if not union else len(lhs & rhs) / len(union)


def _distance(lhs: tuple[float, float, float], rhs: tuple[float, float, float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(lhs, rhs)))


def _match_clusters(
    baseline: tuple[GroundClusterRecord, ...], candidate: tuple[GroundClusterRecord, ...]
) -> list[dict[str, Any]]:
    choices: list[tuple[float, int, int]] = []
    for baseline_index, left in enumerate(baseline):
        left_members = set(left.members)
        for candidate_index, right in enumerate(candidate):
            right_members = set(right.members)
            union = left_members | right_members
            iou = len(left_members & right_members) / len(union) if union else 1.0
            choices.append((iou, baseline_index, candidate_index))
    choices.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_left: set[int] = set()
    used_right: set[int] = set()
    matches: list[dict[str, Any]] = []
    for iou, left_index, right_index in choices:
        if left_index in used_left or right_index in used_right:
            continue
        used_left.add(left_index)
        used_right.add(right_index)
        matches.append({
            "baseline_index": left_index, "candidate_index": right_index,
            "status": "matched", "iou": iou,
            "centroid_error_m": _distance(baseline[left_index].centroid,
                                          candidate[right_index].centroid),
        })
    matches.sort(key=lambda item: (-item["iou"], item["baseline_index"], item["candidate_index"]))
    matches.extend({
        "baseline_index": index, "candidate_index": None, "status": "unmatched",
        "iou": None, "centroid_error_m": None,
    } for index in range(len(baseline)) if index not in used_left)
    matches.extend({
        "baseline_index": None, "candidate_index": index, "status": "unmatched",
        "iou": None, "centroid_error_m": None,
    } for index in range(len(candidate)) if index not in used_right)
    return matches


def _quality_compatibility(a: GroundFrameRecord, b: GroundFrameRecord) -> tuple[bool, str, str]:
    capabilities_equal = (
        a.semantic_quality.capability == b.semantic_quality.capability and
        a.instance_quality.capability == b.instance_quality.capability and
        a.semantic_quality.truth_present == b.semantic_quality.truth_present and
        a.instance_quality.truth_present == b.instance_quality.truth_present)
    statuses_equal = (
        a.quality_status == b.quality_status and
        a.semantic_quality.status == b.semantic_quality.status and
        a.instance_quality.status == b.instance_quality.status)
    failed = (
        a.quality_status == "failed" or b.quality_status == "failed" or
        a.quality_required_failure or b.quality_required_failure)
    unavailable_capabilities = (
        a.semantic_quality.capability in {"optional", "partial", "absent"} and
        a.instance_quality.capability in {"optional", "partial", "absent"})
    unavailable_pair = (
        a.quality_status == b.quality_status == "not_available" and unavailable_capabilities)
    compatible = capabilities_equal and statuses_equal and not failed and (
        a.quality_status == b.quality_status == "passed" or unavailable_pair)
    if compatible:
        return True, a.quality_status, "quality capability and status are compatible"
    return False, "incompatible", "quality capability/status mismatch or failed quality"


def compare_payloads(
    a: GroundFrameRecord, b: GroundFrameRecord, thresholds: GroundThresholds
) -> GroundComparison:
    """按身份、体素、地面、平面和一对一聚类顺序生成完整门禁报告。"""

    gates: list[GroundGate] = []
    identity_ok = (a.dataset_id, a.frame_id, a.source_sha256) == (
        b.dataset_id, b.frame_id, b.source_sha256)
    gates.append(_gate("frame_identity", "frame", {
        "baseline": [a.dataset_id, a.frame_id, a.source_sha256],
        "candidate": [b.dataset_id, b.frame_id, b.source_sha256],
    }, "exact", "==", identity_ok,
        "frame/dataset/source identity mismatch" if not identity_ok else "passed"))

    counts_ok = a.counts == b.counts
    gates.append(_gate("counts", "pipeline stage counts", {
        "baseline": a.counts.to_dict(), "candidate": b.counts.to_dict(),
    }, "exact", "==", counts_ok,
        "pipeline stage counts differ" if not counts_ok else "passed"))

    cleanup_ok = set(a.cleaned_source_point_ids) == set(b.cleaned_source_point_ids)
    gates.append(_gate("cleanup_source_ids", "source_point_id",
                       {"baseline_count": len(a.cleaned_source_point_ids),
                        "candidate_count": len(b.cleaned_source_point_ids)},
                       "exact set", "==", cleanup_ok,
                       "finite cleanup source ID sets differ" if not cleanup_ok else "passed"))

    a_voxels = {voxel.key: voxel for voxel in a.voxel_provenance}
    b_voxels = {voxel.key: voxel for voxel in b.voxel_provenance}
    voxel_keys_ok = set(a_voxels) == set(b_voxels)
    gates.append(_gate("voxel_keys", "voxel_key",
                       {"baseline_count": len(a_voxels), "candidate_count": len(b_voxels)},
                       "exact set", "==", voxel_keys_ok,
                       "authoritative voxel_key sets differ" if not voxel_keys_ok else "passed"))

    shared_keys = sorted(set(a_voxels) & set(b_voxels))
    contributor_ok = voxel_keys_ok and all(
        set(a_voxels[key].contributors) == set(b_voxels[key].contributors) and
        len(a_voxels[key].contributors) == len(b_voxels[key].contributors) and
        a_voxels[key].truth_semantic == b_voxels[key].truth_semantic and
        (a_voxels[key].truth_instance_ids == b_voxels[key].truth_instance_ids
         if a_voxels[key].truth_instance_ids is None or
         b_voxels[key].truth_instance_ids is None else
         set(a_voxels[key].truth_instance_ids) == set(b_voxels[key].truth_instance_ids))
        for key in shared_keys)
    gates.append(_gate("voxel_contributors_and_truth", "voxel_key/source_point_id",
                       {"compared_voxels": len(shared_keys)}, "exact per voxel", "==",
                       contributor_ok,
                       "voxel contributors or aggregated truth identities differ"
                       if not contributor_ok else "passed"))

    a_ground = {item.key for item in a.ground_mask if item.ground}
    b_ground = {item.key for item in b.ground_mask if item.ground}
    ground_jaccard = _jaccard(a_ground, b_ground)
    gates.append(_gate("ground_jaccard", "voxel_key", ground_jaccard,
                       thresholds.ground_jaccard_min, ">=",
                       voxel_keys_ok and ground_jaccard >= thresholds.ground_jaccard_min))

    plane_a = _canonical_plane(a.plane_coefficients)
    plane_b = _canonical_plane(b.plane_coefficients)
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(plane_a[:3], plane_b[:3]))))
    angle = math.acos(dot)
    offset = abs(plane_a[3] - plane_b[3])
    gates.append(_gate("plane_angle", "normalized_plane", angle,
                       thresholds.plane_angle_max_rad, "<=",
                       angle <= thresholds.plane_angle_max_rad))
    gates.append(_gate("plane_offset", "normalized_plane", offset,
                       thresholds.plane_offset_max_m, "<=",
                       offset <= thresholds.plane_offset_max_m))

    count_delta = abs(len(a.clusters) - len(b.clusters))
    gates.append(_gate("cluster_count_delta", "cluster", count_delta,
                       thresholds.cluster_count_delta_max, "<=",
                       count_delta <= thresholds.cluster_count_delta_max))
    matches = _match_clusters(a.clusters, b.clusters)
    matched = [item for item in matches if item["status"] == "matched"]
    iou_ok = all(item["iou"] >= thresholds.cluster_iou_min for item in matched)
    centroid_ok = all(item["centroid_error_m"] <= thresholds.centroid_error_max_m
                      for item in matched)
    gates.append(_gate("cluster_member_iou", "voxel_key cluster members", matches,
                       thresholds.cluster_iou_min, "each >=", iou_ok,
                       "one-to-one member IoU failed" if not iou_ok else "passed"))
    gates.append(_gate("cluster_centroid_error", "cluster centroid", matches,
                       thresholds.centroid_error_max_m, "each <=", centroid_ok,
                       "one-to-one centroid error failed" if not centroid_ok else "passed"))

    quality_compatible, quality_status, quality_reason = _quality_compatibility(a, b)
    gates.append(_gate("quality_compatibility", "quality capability/status", {
        "baseline": {
            "status": a.quality_status,
            "semantic": [a.semantic_quality.capability, a.semantic_quality.status],
            "instance": [a.instance_quality.capability, a.instance_quality.status],
            "truth_present": [a.semantic_quality.truth_present, a.instance_quality.truth_present],
        },
        "candidate": {
            "status": b.quality_status,
            "semantic": [b.semantic_quality.capability, b.semantic_quality.status],
            "instance": [b.instance_quality.capability, b.instance_quality.status],
            "truth_present": [b.semantic_quality.truth_present, b.instance_quality.truth_present],
        },
    }, "equal compatible capabilities and statuses", "==", quality_compatible, quality_reason))

    correctness_pass = all(gate.passed for gate in gates)
    return GroundComparison(
        a.dataset_id, a.frame_id, a.run_id, b.run_id,
        a.case if a.case == b.case else f"{a.case}/{b.case}", tuple(gates),
        correctness_pass, quality_status, correctness_pass and quality_compatible)
