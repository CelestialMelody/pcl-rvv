"""严格 JSONL 解析与 A/B 正确性门禁合同。"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runner.app_registry import load_runtime_adapter
from runner.correctness import (
    RecordLoadError, compare_board_collection, load_adapter_outputs,
    main as correctness_main,
)
from apps.lidar_ground_cluster.runtime import correctness_comparator, output_parsing
from runner.models import FrameRecord, Thresholds


CLI_ERROR_FIELDS = {
    "status", "category", "case", "baseline_run_id", "candidate_run_id",
    "side", "path", "line", "frame_identity", "missing_in_baseline",
    "missing_in_candidate", "message",
}


def record_payload(*, frame_id: str = "frame-0000") -> dict:
    """构造最小但完整的 correctness 记录。"""

    return {
        "status": "success",
        "error": {"code": "none", "message": ""},
        "dataset_id": "synthetic-v1",
        "frame_id": frame_id,
        "source_sha256": "a" * 64,
        "sac_seed": 12345,
        "timing_mode": "correctness",
        "counts": {"input": 4, "cleaned": 4, "roi": 4, "voxel": 4,
                   "ground": 2, "obstacle": 2},
        "cleaned_source_point_ids": [10, 11, 12, 13],
        "roi_source_point_ids": [10, 11, 12, 13],
        "voxel_provenance": [
            {"voxel_key": [0, 0, 0], "centroid_index": 0,
             "contributors": [10], "truth_semantic": "ground",
             "truth_instance_ids": []},
            {"voxel_key": [1, 0, 0], "centroid_index": 1,
             "contributors": [11], "truth_semantic": "ground",
             "truth_instance_ids": []},
            {"voxel_key": [2, 0, 0], "centroid_index": 2,
             "contributors": [12], "truth_semantic": "obstacle",
             "truth_instance_ids": [7]},
            {"voxel_key": [3, 0, 0], "centroid_index": 3,
             "contributors": [13], "truth_semantic": "obstacle",
             "truth_instance_ids": [7]},
        ],
        "plane_coefficients": [0.0, 0.0, 1.0, 0.0],
        "ground_mask": [
            {"voxel_key": [0, 0, 0], "ground": True},
            {"voxel_key": [1, 0, 0], "ground": True},
            {"voxel_key": [2, 0, 0], "ground": False},
            {"voxel_key": [3, 0, 0], "ground": False},
        ],
        "clusters": [{"members": [[2, 0, 0], [3, 0, 0]],
                      "centroid": [2.5, 0.0, 0.0]}],
        "quality": {
            "status": "passed", "required_failure": False, "errors": [],
            "semantic": {
                "capability": "required", "status": "available",
                "truth_present": True,
                "labeled_numerator": 4, "eligible_denominator": 4,
                "coverage": 1.0,
                "ground": {"tp": 2, "fp": 0, "fn": 0,
                           "precision": 1.0, "recall": 1.0, "f1": 1.0},
                "obstacle": {"tp": 2, "fp": 0, "fn": 0,
                             "precision": 1.0, "recall": 1.0, "f1": 1.0},
            },
            "instance": {
                "capability": "required", "status": "available",
                "truth_present": True,
                "labeled_numerator": 2, "eligible_denominator": 2,
                "coverage": 1.0, "truth_instance_count": 1,
                "predicted_instance_count": 1, "matched_instance_count": 1,
                "matching_rate": 1.0, "false_merges": 0,
                "false_splits": 0, "matched_centroid_error_m": 0.0,
                "matched_size_error_points": 0.0,
            },
        },
        "stage_ms": {
            "finite_cleanup_ms": 0.1, "roi_ms": 0.1,
            "voxel_grid_ms": 0.1, "sac_ms": 0.1,
            "ground_removal_ms": 0.1, "clustering_ms": 0.1,
            "normalization_ms": 0.1,
        },
        "compute_only_ms": 1.0,
        "serialization_ms": 0.1,
        "full_e2e_ms": 1.2,
    }


def make_quality_unavailable(payload: dict, capability: str = "optional") -> None:
    """把真实 quality schema 改为没有可用标签时的合法形状。"""

    payload["quality"] = {
        "status": "not_available", "required_failure": False, "errors": [],
        "semantic": {
            "capability": capability, "status": "not_available",
            "truth_present": False,
            "labeled_numerator": None, "eligible_denominator": None,
            "coverage": None,
            "ground": {"tp": None, "fp": None, "fn": None,
                       "precision": None, "recall": None, "f1": None},
            "obstacle": {"tp": None, "fp": None, "fn": None,
                         "precision": None, "recall": None, "f1": None},
        },
        "instance": {
            "capability": capability, "status": "not_available",
            "truth_present": False,
            "labeled_numerator": None, "eligible_denominator": None,
            "coverage": None, "truth_instance_count": None,
            "predicted_instance_count": None, "matched_instance_count": None,
            "matching_rate": None, "false_merges": None,
            "false_splits": None, "matched_centroid_error_m": None,
            "matched_size_error_points": None,
        },
    }
    for voxel in payload["voxel_provenance"]:
        voxel["truth_semantic"] = None
        voxel["truth_instance_ids"] = None


def add_truth_presence(payload: dict, semantic: bool = True,
                       instance: bool = True) -> None:
    payload["quality"]["semantic"]["truth_present"] = semantic
    payload["quality"]["instance"]["truth_present"] = instance


def sync_counts_and_semantic_quality(payload: dict) -> None:
    """按逐体素真值与 mask 重算 fixture 的可推导 count/语义质量。"""

    ground_by_key = {tuple(item["voxel_key"]): item["ground"]
                     for item in payload["ground_mask"]}
    payload["counts"]["voxel"] = len(payload["ground_mask"])
    payload["counts"]["ground"] = sum(ground_by_key.values())
    payload["counts"]["obstacle"] = len(ground_by_key) - payload["counts"]["ground"]
    pairs: list[tuple[bool, bool]] = []
    for voxel in payload["voxel_provenance"]:
        semantic = voxel["truth_semantic"]
        if semantic in {"ground", "obstacle"}:
            pairs.extend((ground_by_key[tuple(voxel["voxel_key"])],
                          semantic == "ground")
                         for _ in voxel["contributors"])

    def binary(positive_ground: bool) -> dict:
        prediction = [item[0] == positive_ground for item in pairs]
        truth = [item[1] == positive_ground for item in pairs]
        tp = sum(a and b for a, b in zip(prediction, truth))
        fp = sum(a and not b for a, b in zip(prediction, truth))
        fn = sum(not a and b for a, b in zip(prediction, truth))

        def ratio(numerator: int, denominator: int) -> float | None:
            return None if denominator == 0 else numerator / denominator

        return {
            "tp": tp, "fp": fp, "fn": fn,
            "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "f1": ratio(2 * tp, 2 * tp + fp + fn),
        }

    semantic = payload["quality"]["semantic"]
    semantic.update({
        "status": "available", "labeled_numerator": len(pairs),
        "eligible_denominator": len(pairs), "coverage": 1.0,
        "ground": binary(True), "obstacle": binary(False),
    })


def make_instance_present_but_unavailable(payload: dict,
                                          capability: str = "partial") -> None:
    payload["quality"]["instance"] = {
        "capability": capability, "status": "not_available",
        "truth_present": True,
        "labeled_numerator": None, "eligible_denominator": None,
        "coverage": None, "truth_instance_count": None,
        "predicted_instance_count": None, "matched_instance_count": None,
        "matching_rate": None, "false_merges": None, "false_splits": None,
        "matched_centroid_error_m": None, "matched_size_error_points": None,
    }


def sync_instance_quality(payload: dict) -> None:
    """按 fixture 的实例聚合真值与 cluster members 重算实例质量。"""

    voxels = {tuple(item["voxel_key"]): item
              for item in payload["voxel_provenance"]}
    truth: dict[int, set[int]] = {}
    for voxel in voxels.values():
        if voxel["truth_semantic"] != "obstacle":
            continue
        for instance_id in voxel["truth_instance_ids"] or []:
            truth.setdefault(instance_id, set()).update(voxel["contributors"])
    if not truth:
        make_instance_present_but_unavailable(
            payload, payload["quality"]["instance"]["capability"])
        payload["quality"]["status"] = (
            "passed" if payload["quality"]["semantic"]["status"] == "available"
            else "not_available")
        return

    predicted: list[set[int]] = []
    for cluster in payload["clusters"]:
        source_ids: set[int] = set()
        for member in cluster["members"]:
            voxel = voxels[tuple(member)]
            if voxel["truth_semantic"] == "obstacle" and voxel["truth_instance_ids"]:
                source_ids.update(voxel["contributors"])
        if source_ids:
            predicted.append(source_ids)

    candidates: list[tuple[float, int, int]] = []
    false_splits = 0
    for truth_id, truth_ids in truth.items():
        overlaps = 0
        for index, predicted_ids in enumerate(predicted):
            intersection = truth_ids & predicted_ids
            if intersection:
                overlaps += 1
                candidates.append((len(intersection) / len(truth_ids | predicted_ids),
                                   truth_id, index))
        false_splits += overlaps > 1
    false_merges = sum(
        sum(bool(ids & truth_ids) for truth_ids in truth.values()) > 1
        for ids in predicted)
    used_truth: set[int] = set()
    used_predicted: set[int] = set()
    size_error = 0.0
    for _, truth_id, predicted_index in sorted(
            candidates, key=lambda item: (-item[0], item[1], item[2])):
        if truth_id in used_truth or predicted_index in used_predicted:
            continue
        used_truth.add(truth_id)
        used_predicted.add(predicted_index)
        size_error += abs(len(truth[truth_id]) - len(predicted[predicted_index]))
    matched = len(used_truth)
    eligible = sum(len(ids) for ids in truth.values())
    labeled = sum(len(ids) for ids in predicted)
    payload["quality"]["instance"].update({
        "truth_present": True, "status": "available",
        "labeled_numerator": labeled, "eligible_denominator": eligible,
        "coverage": labeled / eligible, "truth_instance_count": len(truth),
        "predicted_instance_count": len(predicted),
        "matched_instance_count": matched,
        "matching_rate": matched / len(truth), "false_merges": false_merges,
        "false_splits": false_splits,
        "matched_centroid_error_m": 0.0 if matched else None,
        "matched_size_error_points": size_error / matched if matched else None,
    })
    payload["quality"]["status"] = "passed"


class StrictFrameRecordTests(unittest.TestCase):
    def test_rejects_non_finite_and_boolean_numbers(self) -> None:
        payload = record_payload()
        payload["plane_coefficients"][0] = math.nan
        with self.assertRaisesRegex(ValueError, "finite"):
            FrameRecord.from_mapping(payload)
        payload = record_payload()
        payload["counts"]["input"] = True
        with self.assertRaisesRegex(ValueError, "integer"):
            FrameRecord.from_mapping(payload)

    def test_rejects_duplicate_source_ids_and_voxel_keys(self) -> None:
        payload = record_payload()
        payload["cleaned_source_point_ids"][1] = 10
        with self.assertRaisesRegex(ValueError, "duplicate"):
            FrameRecord.from_mapping(payload)
        payload = record_payload()
        payload["voxel_provenance"][1]["voxel_key"] = [0, 0, 0]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            FrameRecord.from_mapping(payload)

    def test_rejects_malformed_identity_plane_cluster_and_status(self) -> None:
        mutations = (
            ("identity", lambda p: p.__setitem__("frame_id", "")),
            ("plane", lambda p: p.__setitem__("plane_coefficients", [0, 0, 0, 0])),
            ("cluster", lambda p: p["clusters"][0].__setitem__("members", [])),
            ("status", lambda p: p.__setitem__("status", "ok")),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                payload = record_payload()
                mutate(payload)
                with self.assertRaises(ValueError):
                    FrameRecord.from_mapping(payload)

    def test_jsonl_loader_preserves_strict_parsing_and_rejects_duplicate_frames(self) -> None:
        # 严格解析由应用执行；原始重复 key（对象键）必须到达应用，不能在共享层重新编码时丢失。
        text = json.dumps(record_payload()) + "\n"
        other_source = record_payload()
        other_source["source_sha256"] = "b" * 64
        cases = (
            (text + text, "duplicate frame", 2),
            (text + json.dumps(other_source) + "\n", "duplicate frame", 2),
            (text.replace("0.0", "NaN", 1), "non-standard", 1),
            (text.replace('"status": "success"',
                          '"status": "error", "status": "success"', 1), "duplicate JSON", 1),
            (text.replace('"input": 4', '"input": 0, "input": 4', 1), "duplicate JSON", 1),
        )
        adapter = load_runtime_adapter(ROOT, "lidar_ground_cluster")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.jsonl"
            for payload, message, line in cases:
                with self.subTest(message=message, line=line):
                    path.write_text(payload, encoding="utf-8")
                    with self.assertRaisesRegex(RecordLoadError, message) as caught:
                        load_adapter_outputs(
                            path, adapter=adapter, app_id="lidar_ground_cluster",
                            case="smoke", mode="synthetic_pcd", run_id="run-a")
                    self.assertEqual(caught.exception.path, path)
                    self.assertEqual(caught.exception.side, "input")
                    self.assertEqual(caught.exception.line, line)
                    self.assertEqual(caught.exception.identity, ("synthetic-v1", "frame-0000"))

    def test_quality_schema_rejects_unknown_missing_enum_bool_and_nonfinite(self) -> None:
        mutations = (
            lambda q: q.__setitem__("unknown", 1),
            lambda q: q["semantic"].pop("coverage"),
            lambda q: q["semantic"].__setitem__("status", "bogus"),
            lambda q: q["semantic"]["ground"].__setitem__("precision", True),
            lambda q: q["instance"].__setitem__("matching_rate", math.inf),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                payload = record_payload()
                mutation(payload["quality"])
                with self.assertRaises(ValueError):
                    FrameRecord.from_mapping(payload)

    def test_quality_schema_rejects_cross_field_inconsistency(self) -> None:
        payload = record_payload()
        payload["quality"]["semantic"]["labeled_numerator"] = 5
        with self.assertRaisesRegex(ValueError, "numerator"):
            FrameRecord.from_mapping(payload)
        payload = record_payload()
        make_quality_unavailable(payload, "absent")
        payload["quality"]["semantic"]["ground"]["tp"] = 0
        with self.assertRaisesRegex(ValueError, "null"):
            FrameRecord.from_mapping(payload)

    def test_quality_recomputes_all_ratios_and_rejects_false_nulls(self) -> None:
        mutations = (
            ("semantic coverage", lambda q: q["semantic"].__setitem__("coverage", 0.25)),
            ("ground precision", lambda q: q["semantic"]["ground"].__setitem__("precision", 0.25)),
            ("ground recall", lambda q: q["semantic"]["ground"].__setitem__("recall", 0.25)),
            ("ground f1", lambda q: q["semantic"]["ground"].__setitem__("f1", 0.25)),
            ("instance coverage", lambda q: q["instance"].__setitem__("coverage", 0.25)),
            ("matching rate", lambda q: q["instance"].__setitem__("matching_rate", 0.25)),
            ("centroid null", lambda q: q["instance"].__setitem__("matched_centroid_error_m", None)),
            ("size null", lambda q: q["instance"].__setitem__("matched_size_error_points", None)),
        )
        for label, mutation in mutations:
            with self.subTest(label=label):
                payload = record_payload()
                mutation(payload["quality"])
                with self.assertRaises(ValueError):
                    FrameRecord.from_mapping(payload)

    def test_fixed_six_decimal_ratio_tolerance_is_narrow(self) -> None:
        payload = record_payload()
        payload["quality"]["semantic"]["ground"]["precision"] = 0.9999995
        FrameRecord.from_mapping(payload)
        payload["quality"]["semantic"]["ground"]["precision"] = 0.9999994
        with self.assertRaisesRegex(ValueError, "numerator"):
            FrameRecord.from_mapping(payload)

    def test_binary_ratio_zero_denominators_and_instance_error_nullability(self) -> None:
        payload = record_payload()
        payload["quality"]["semantic"]["ground"] = {
            "tp": 0, "fp": 0, "fn": 2,
            "precision": None, "recall": 0.0, "f1": 0.0,
        }
        payload["quality"]["semantic"]["obstacle"] = {
            "tp": 0, "fp": 2, "fn": 0,
            "precision": 0.0, "recall": None, "f1": 0.0,
        }
        payload["quality"]["semantic"].update({
            "labeled_numerator": 2, "eligible_denominator": 4,
            "coverage": 0.5,
        })
        FrameRecord.from_mapping(payload)

        payload["quality"]["semantic"]["ground"]["recall"] = None
        with self.assertRaises(ValueError):
            FrameRecord.from_mapping(payload)

        payload = record_payload()
        payload["quality"]["instance"].update({
            "labeled_numerator": 0,
            "coverage": 0.0,
            "predicted_instance_count": 0,
            "matched_instance_count": 0,
            "matching_rate": 0.0,
            "matched_centroid_error_m": None,
            "matched_size_error_points": None,
        })
        FrameRecord.from_mapping(payload)
        payload["quality"]["instance"]["matched_centroid_error_m"] = 0.0
        with self.assertRaisesRegex(ValueError, "null"):
            FrameRecord.from_mapping(payload)

    def test_counts_hierarchy_partition_and_mask_are_strict(self) -> None:
        mutations = (
            lambda p: p["counts"].__setitem__("input", 3),
            lambda p: p["counts"].__setitem__("obstacle", 3),
            lambda p: p["counts"].update({"ground": 0, "obstacle": 4}),
        )
        for mutation in mutations:
            payload = record_payload()
            mutation(payload)
            with self.assertRaises(ValueError):
                FrameRecord.from_mapping(payload)

    def test_absent_quality_accepts_only_null_numeric_payload(self) -> None:
        payload = record_payload()
        make_quality_unavailable(payload, "absent")
        record = FrameRecord.from_mapping(payload)
        self.assertEqual(record.semantic_quality.capability, "absent")
        self.assertIsNone(record.semantic_quality.labeled_numerator)
        self.assertTrue(all(voxel.truth_instance_ids is None
                            for voxel in record.voxel_provenance))

    def test_truth_presence_is_independent_of_metric_availability(self) -> None:
        all_ignore = record_payload()
        make_quality_unavailable(all_ignore, "partial")
        add_truth_presence(all_ignore, semantic=True, instance=False)
        for voxel in all_ignore["voxel_provenance"]:
            voxel["truth_semantic"] = "ignore"
        record = FrameRecord.from_mapping(all_ignore)
        self.assertTrue(record.semantic_quality.truth_present)
        self.assertEqual(record.semantic_quality.status, "not_available")

        no_instances = record_payload()
        add_truth_presence(no_instances)
        make_instance_present_but_unavailable(no_instances)
        no_instances["quality"]["instance"]["truth_present"] = True
        for voxel in no_instances["voxel_provenance"]:
            voxel["truth_instance_ids"] = []
        record = FrameRecord.from_mapping(no_instances)
        self.assertTrue(record.instance_quality.truth_present)
        self.assertEqual(record.instance_quality.status, "not_available")

        missing = record_payload()
        make_quality_unavailable(missing)
        add_truth_presence(missing, semantic=False, instance=False)
        record = FrameRecord.from_mapping(missing)
        self.assertFalse(record.semantic_quality.truth_present)
        self.assertFalse(record.instance_quality.truth_present)

    def test_absent_forbids_truth_presence(self) -> None:
        payload = record_payload()
        make_quality_unavailable(payload, "absent")
        add_truth_presence(payload, semantic=True, instance=False)
        with self.assertRaisesRegex(ValueError, "absent"):
            FrameRecord.from_mapping(payload)


class CorrectnessGateTests(unittest.TestCase):
    def compare(self, a: dict, b: dict):
        thresholds = Thresholds()
        return correctness_comparator.compare_payloads(
            FrameRecord.from_mapping(a, run_id="baseline", case="smoke"),
            FrameRecord.from_mapping(b, run_id="candidate", case="smoke"),
            output_parsing.GroundThresholds(
                thresholds.ground_jaccard_min, thresholds.plane_angle_max_rad,
                thresholds.plane_offset_max_m, thresholds.cluster_count_delta_max,
                thresholds.cluster_iou_min, thresholds.centroid_error_max_m),
        )

    def test_identical_and_empty_records_pass(self) -> None:
        report = self.compare(record_payload(), record_payload())
        self.assertTrue(report.correctness_pass)
        self.assertTrue(report.eligible_for_performance)
        self.assertTrue(all(gate.passed for gate in report.gates))

        empty_a = record_payload()
        empty_b = record_payload()
        for payload in (empty_a, empty_b):
            payload["counts"] = {key: 0 for key in payload["counts"]}
            payload["cleaned_source_point_ids"] = []
            payload["roi_source_point_ids"] = []
            payload["voxel_provenance"] = []
            payload["ground_mask"] = []
            payload["clusters"] = []
            make_quality_unavailable(payload)
        self.assertTrue(self.compare(empty_a, empty_b).correctness_pass)

    def test_identity_cleanup_voxel_and_contributor_mismatches_fail(self) -> None:
        def cleanup_change(payload: dict) -> None:
            payload["cleaned_source_point_ids"].append(99)
            payload["counts"]["cleaned"] += 1
            payload["counts"]["input"] += 1

        def voxel_change(payload: dict) -> None:
            payload["voxel_provenance"][0]["contributors"] = [10, 11]
            payload["voxel_provenance"].pop(1)
            payload["ground_mask"].pop(1)
            sync_counts_and_semantic_quality(payload)

        def contributor_change(payload: dict) -> None:
            payload["voxel_provenance"][0]["contributors"] = [11]
            payload["voxel_provenance"][1]["contributors"] = [10]

        changes = (
            lambda p: p.__setitem__("dataset_id", "other"),
            cleanup_change,
            voxel_change,
            contributor_change,
            lambda p: p["voxel_provenance"][0].__setitem__("truth_semantic", "obstacle"),
        )
        for change in changes:
            with self.subTest(change=change):
                candidate = record_payload()
                change(candidate)
                self.assertFalse(self.compare(record_payload(), candidate).correctness_pass)

    def test_counts_are_preserved_and_compared_as_a_hard_gate(self) -> None:
        candidate = record_payload()
        candidate["counts"]["input"] = 5
        report = self.compare(record_payload(), candidate)
        gate = next(item for item in report.gates if item.name == "counts")
        self.assertFalse(gate.passed)
        self.assertFalse(report.eligible_for_performance)

    def test_plane_angle_and_offset_threshold_boundaries(self) -> None:
        candidate = record_payload()
        angle = 1.0e-4
        candidate["plane_coefficients"] = [math.sin(angle), 0.0,
                                             math.cos(angle), 1.0e-3]
        self.assertTrue(self.compare(record_payload(), candidate).correctness_pass)
        candidate["plane_coefficients"] = [math.sin(1.01e-4), 0.0,
                                             math.cos(1.01e-4), 1.01e-3]
        self.assertFalse(self.compare(record_payload(), candidate).correctness_pass)

    def test_plane_direction_is_normalized_and_zero_normal_rejected(self) -> None:
        candidate = record_payload()
        candidate["plane_coefficients"] = [0.0, 0.0, -2.0, 0.0]
        self.assertTrue(self.compare(record_payload(), candidate).correctness_pass)
        candidate["plane_coefficients"] = [0.0, 0.0, 0.0, 1.0]
        with self.assertRaisesRegex(ValueError, "normal"):
            FrameRecord.from_mapping(candidate)

    def test_plane_direction_uses_z_then_y_then_x_with_near_zero_rule(self) -> None:
        pairs = (
            ([-1e-15, 0.0, 1.0, 0.0], [1e-15, 0.0, 1.0, 0.0]),
            ([1.0, -1e-15, 0.0, 0.0], [-1.0, 1e-15, 0.0, 0.0]),
            ([-1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]),
        )
        for left, right in pairs:
            baseline, candidate = record_payload(), record_payload()
            baseline["plane_coefficients"] = left
            candidate["plane_coefficients"] = right
            self.assertTrue(self.compare(baseline, candidate).correctness_pass)

    def test_ground_jaccard_failure_is_reported(self) -> None:
        candidate = record_payload()
        candidate["ground_mask"][1]["ground"] = False
        sync_counts_and_semantic_quality(candidate)
        report = self.compare(record_payload(), candidate)
        gate = next(g for g in report.gates if g.name == "ground_jaccard")
        self.assertFalse(gate.passed)
        self.assertEqual(gate.domain, "voxel_key")

    def test_cluster_matching_is_one_to_one_with_stable_tie_break(self) -> None:
        baseline = record_payload()
        baseline["clusters"] = [
            {"members": [[2, 0, 0]], "centroid": [2.0, 0.0, 0.0]},
            {"members": [[3, 0, 0]], "centroid": [3.0, 0.0, 0.0]},
        ]
        sync_instance_quality(baseline)
        candidate = record_payload()
        candidate["clusters"] = [
            {"members": [[2, 0, 0], [3, 0, 0]], "centroid": [2.5, 0.0, 0.0]},
        ]
        sync_instance_quality(candidate)
        report = self.compare(baseline, candidate)
        self.assertFalse(report.correctness_pass)
        matched = next(g for g in report.gates if g.name == "cluster_member_iou")
        self.assertEqual(len(matched.observed), 2)

    def test_cluster_unmatched_results_are_symmetric(self) -> None:
        empty = record_payload()
        empty["clusters"] = []
        sync_instance_quality(empty)
        one = record_payload()
        for left, right in ((empty, one), (one, empty)):
            report = self.compare(left, right)
            self.assertTrue(report.correctness_pass)
            observed = next(g for g in report.gates
                            if g.name == "cluster_member_iou").observed
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[0]["status"], "unmatched")

    def test_cluster_count_delta_one_passes_and_two_fails(self) -> None:
        baseline = record_payload()
        baseline["clusters"] = []
        sync_instance_quality(baseline)
        one = record_payload()
        one["clusters"] = [record_payload()["clusters"][0]]
        self.assertTrue(self.compare(baseline, one).correctness_pass)
        two = record_payload()
        two["clusters"] = [
            {"members": [[2, 0, 0]], "centroid": [2.0, 0.0, 0.0]},
            {"members": [[3, 0, 0]], "centroid": [3.0, 0.0, 0.0]},
        ]
        sync_instance_quality(two)
        self.assertFalse(self.compare(baseline, two).correctness_pass)

    def test_all_six_thresholds_accept_equality_and_reject_outside(self) -> None:
        # Plane angle and offset are checked independently at equality and above.
        for field, equal, outside in (
            ("angle", 1.0e-4, 1.01e-4),
            ("offset", 1.0e-3, 1.01e-3),
            ("centroid", 1.0e-3, 1.01e-3),
        ):
            equal_record, outside_record = record_payload(), record_payload()
            if field == "angle":
                equal_record["plane_coefficients"] = [math.sin(equal), 0, math.cos(equal), 0]
                outside_record["plane_coefficients"] = [math.sin(outside), 0, math.cos(outside), 0]
            elif field == "offset":
                equal_record["plane_coefficients"][3] = equal
                outside_record["plane_coefficients"][3] = outside
            else:
                equal_record["clusters"][0]["centroid"][0] += equal
                outside_record["clusters"][0]["centroid"][0] += outside
            self.assertTrue(self.compare(record_payload(), equal_record).correctness_pass)
            self.assertFalse(self.compare(record_payload(), outside_record).correctness_pass)

        empty = record_payload()
        empty["clusters"] = []
        sync_instance_quality(empty)
        self.assertTrue(self.compare(empty, record_payload()).correctness_pass)
        two = record_payload()
        two["clusters"] = [
            {"members": [[2, 0, 0]], "centroid": [2, 0, 0]},
            {"members": [[3, 0, 0]], "centroid": [3, 0, 0]},
        ]
        sync_instance_quality(two)
        self.assertFalse(self.compare(empty, two).correctness_pass)

        baseline, equal_iou, outside_iou = self._large_cluster_records()
        self.assertTrue(self.compare(baseline, equal_iou).correctness_pass)
        self.assertFalse(self.compare(baseline, outside_iou).correctness_pass)
        equal_ground, outside_ground = self._ground_threshold_records()
        self.assertTrue(self.compare(equal_ground[0], equal_ground[1]).correctness_pass)
        self.assertFalse(self.compare(outside_ground[0], outside_ground[1]).correctness_pass)

    @staticmethod
    def _large_cluster_records() -> tuple[dict, dict, dict]:
        payloads = [record_payload() for _ in range(3)]
        for payload in payloads:
            ids = list(range(1000, 1100))
            payload["counts"] = {"input": 100, "cleaned": 100, "roi": 100,
                                 "voxel": 100, "ground": 0, "obstacle": 100}
            payload["cleaned_source_point_ids"] = ids
            payload["roi_source_point_ids"] = ids
            payload["voxel_provenance"] = [
                {"voxel_key": [i, 0, 0], "centroid_index": i,
                 "contributors": [1000 + i], "truth_semantic": "obstacle",
                 "truth_instance_ids": [7]} for i in range(100)]
            payload["ground_mask"] = [
                {"voxel_key": [i, 0, 0], "ground": False} for i in range(100)]
        payloads[0]["clusters"] = [{"members": [[i, 0, 0] for i in range(100)],
                                    "centroid": [0, 0, 0]}]
        payloads[1]["clusters"] = [{"members": [[i, 0, 0] for i in range(99)],
                                    "centroid": [0, 0, 0]}]
        payloads[2]["clusters"] = [{"members": [[i, 0, 0] for i in range(98)],
                                    "centroid": [0, 0, 0]}]
        for payload in payloads:
            sync_counts_and_semantic_quality(payload)
            sync_instance_quality(payload)
        return tuple(payloads)  # type: ignore[return-value]

    @staticmethod
    def _ground_threshold_records() -> tuple[tuple[dict, dict], tuple[dict, dict]]:
        payloads = [record_payload() for _ in range(4)]
        for payload in payloads:
            ids = list(range(2000, 4000))
            payload["counts"] = {"input": 2000, "cleaned": 2000, "roi": 2000,
                                 "voxel": 2000, "ground": 2000, "obstacle": 0}
            payload["cleaned_source_point_ids"] = ids
            payload["roi_source_point_ids"] = ids
            payload["voxel_provenance"] = [
                {"voxel_key": [i, 0, 0], "centroid_index": i,
                 "contributors": [2000 + i], "truth_semantic": "ground",
                 "truth_instance_ids": []} for i in range(2000)]
            payload["ground_mask"] = [
                {"voxel_key": [i, 0, 0], "ground": True} for i in range(2000)]
            payload["clusters"] = []
        payloads[0]["ground_mask"][-1]["ground"] = False
        payloads[1]["ground_mask"][-2]["ground"] = False
        payloads[2]["ground_mask"][-1]["ground"] = False
        payloads[2]["ground_mask"][-2]["ground"] = False
        payloads[3]["ground_mask"][-3]["ground"] = False
        payloads[3]["ground_mask"][-4]["ground"] = False
        for payload in payloads:
            sync_counts_and_semantic_quality(payload)
            make_instance_present_but_unavailable(payload)
        return (payloads[0], payloads[1]), (payloads[2], payloads[3])

    def test_low_cluster_iou_and_centroid_error_fail(self) -> None:
        candidate = record_payload()
        candidate["clusters"][0] = {
            "members": [[2, 0, 0]], "centroid": [2.01, 0.0, 0.0]
        }
        sync_instance_quality(candidate)
        report = self.compare(record_payload(), candidate)
        self.assertFalse(report.correctness_pass)
        self.assertFalse(next(g for g in report.gates
                              if g.name == "cluster_member_iou").passed)
        self.assertFalse(next(g for g in report.gates
                              if g.name == "cluster_centroid_error").passed)

    def test_quality_capability_or_status_regression_blocks_performance(self) -> None:
        candidate = record_payload()
        make_quality_unavailable(candidate)
        report = self.compare(record_payload(), candidate)
        self.assertEqual(report.quality_status, "incompatible")
        self.assertFalse(report.eligible_for_performance)
        reverse = self.compare(candidate, record_payload())
        self.assertEqual(report.correctness_pass, reverse.correctness_pass)
        self.assertFalse(reverse.eligible_for_performance)


class CorrectnessCliTests(unittest.TestCase):
    def run_cli(self, baseline: list[dict], candidate: list[dict]):
        directory = tempfile.TemporaryDirectory()
        root = Path(directory.name)
        paths = [root / "a.jsonl", root / "b.jsonl"]
        for path, rows in zip(paths, (baseline, candidate)):
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        command = [sys.executable, "-m", "runner.correctness", "--baseline",
                   str(paths[0]), "--candidate", str(paths[1]), "--thresholds",
                   "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml"]
        result = subprocess.run(command, cwd=ROOT, text=True,
                                capture_output=True, check=False)
        directory.cleanup()
        return result

    def assert_cli_error(self, completed: subprocess.CompletedProcess[str]) -> dict:
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(len(completed.stderr.splitlines()), 1)
        error = json.loads(completed.stderr)
        self.assertEqual(set(error), CLI_ERROR_FIELDS)
        self.assertEqual(error["status"], "error")
        return error

    def test_cli_and_board_collection_emit_five_correctness_reports(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / "a.jsonl", root / "b.jsonl"]
            payloads = [record_payload(frame_id=f"frame-{i:04d}") for i in range(5)]
            text = "".join(json.dumps(row) + "\n" for row in payloads)
            for path in paths:
                path.write_text(text)
            command = [sys.executable, "-m", "runner.correctness", "--baseline",
                       str(paths[0]), "--candidate", str(paths[1]), "--thresholds",
                       "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml"]
            completed = subprocess.run(command, cwd=Path(__file__).parents[1],
                                       text=True, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            rows = [json.loads(line) for line in completed.stdout.splitlines()]
            self.assertEqual(len(rows), 5)
            self.assertTrue(all(row["correctness_pass"] and
                                row["eligible_for_performance"] for row in rows))

            deployment = root / "deployment"
            collection = root / "collection"
            (deployment / "args").mkdir(parents=True)
            (collection / "runs").mkdir(parents=True)
            (deployment / "correctness-thresholds.yaml").write_bytes(
                (ROOT / "apps/lidar_ground_cluster/config/experiments/"
                 "synthetic-smoke.yaml").read_bytes())
            order_lines = [
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
            ]
            status_lines = [
                "dataset_id\tcase\tframe_id\tside\trun_id\texit_code\tcause_exit_code\t"
                "timed_out\tstdout_path\tstderr_path\n"
            ]
            for index, payload in enumerate(payloads):
                frame_id = payload["frame_id"]
                args_file = f"args/{frame_id}.args"
                (deployment / args_file).write_bytes(
                    f"--dataset-id\0synthetic-v1\0--frame-id\0{frame_id}\0"
                    f"--source-sha256\0{'a' * 64}\0--adapter\0synthetic_pcd\0".encode())
                for sequence_index, side in enumerate(("baseline", "candidate")):
                    run_id = f"{frame_id}-{side}"
                    stdout_path = f"runs/{run_id}/stdout.jsonl"
                    stderr_path = f"runs/{run_id}/stderr.log"
                    run_dir = collection / "runs" / run_id
                    run_dir.mkdir()
                    (run_dir / "stdout.jsonl").write_text(
                        json.dumps(payload) + "\n", encoding="utf-8")
                    (run_dir / "stderr.log").write_text("", encoding="utf-8")
                    order_lines.append(
                        f"synthetic-v1\tsynthetic-smoke\t{frame_id}\t0\t"
                        f"{sequence_index}\t{side}\t{run_id}\t{args_file}\n")
                    status_lines.append(
                        f"synthetic-v1\tsynthetic-smoke\t{frame_id}\t{side}\t{run_id}\t"
                        f"0\t0\tfalse\t{stdout_path}\t{stderr_path}\n")
            (deployment / "order.tsv").write_text("".join(order_lines), encoding="utf-8")
            (collection / "run-status.tsv").write_text("".join(status_lines), encoding="utf-8")

            status, report_path, summary = compare_board_collection(
                collection, deployment, "lidar_ground_cluster")
            self.assertEqual(status, 0)
            self.assertEqual(summary["report_count"], 5)
            reports = [json.loads(line) for line in report_path.read_text(
                encoding="utf-8").splitlines()]
            self.assertEqual(len(reports), 5)
            self.assertTrue(all(row["execution_pass"] and row["parse_pass"] and
                                row["correctness_pass"] for row in reports))

    def test_cli_returns_nonzero_for_missing_identity_and_malformed_quality(self) -> None:
        cases = []
        cases.append(([record_payload()], []))
        mismatch = record_payload()
        mismatch["source_sha256"] = "b" * 64
        cases.append(([record_payload()], [mismatch]))
        malformed = record_payload()
        malformed["quality"]["semantic"]["status"] = "bogus"
        cases.append(([record_payload()], [malformed]))
        for baseline, candidate in cases:
            with self.subTest(candidate=candidate):
                completed = self.run_cli(baseline, candidate)
                self.assertNotEqual(completed.returncode, 0)
                output = completed.stdout or completed.stderr
                self.assertTrue(output.strip())
                json.loads(output.splitlines()[0])

    def test_cli_error_schema_preserves_context_and_missing_identities(self) -> None:
        malformed = record_payload()
        malformed["quality"]["semantic"]["coverage"] = 0.25
        completed = self.run_cli([record_payload()], [malformed])
        self.assertEqual(completed.returncode, 2)
        error = json.loads(completed.stderr)
        self.assertEqual(set(error), CLI_ERROR_FIELDS)
        self.assertEqual(error["category"], "input_parse")
        self.assertEqual(error["side"], "candidate")
        self.assertEqual(error["line"], 1)
        self.assertEqual(error["frame_identity"], {
            "dataset_id": "synthetic-v1", "frame_id": "frame-0000"})
        self.assertEqual(error["case"], "correctness")
        self.assertEqual(error["baseline_run_id"], "baseline")
        self.assertEqual(error["candidate_run_id"], "candidate")
        self.assertTrue(error["path"].endswith("b.jsonl"))

        completed = self.run_cli([record_payload(frame_id="frame-a")],
                                 [record_payload(frame_id="frame-b")])
        self.assertEqual(completed.returncode, 2)
        error = json.loads(completed.stderr)
        self.assertEqual(error["category"], "pairing")
        self.assertEqual(error["side"], "pairing")
        self.assertEqual(error["missing_in_baseline"], [
            {"dataset_id": "synthetic-v1", "frame_id": "frame-b"}])
        self.assertEqual(error["missing_in_candidate"], [
            {"dataset_id": "synthetic-v1", "frame_id": "frame-a"}])

        count_mismatch = record_payload()
        count_mismatch["counts"]["input"] = 5
        completed = self.run_cli([record_payload()], [count_mismatch])
        self.assertEqual(completed.returncode, 2)
        report = json.loads(completed.stdout)
        self.assertFalse(next(gate for gate in report["gates"]
                              if gate["name"] == "counts")["pass"])

    def test_cli_rejects_both_or_either_empty_input_without_vacuous_success(self) -> None:
        identity = {"dataset_id": "synthetic-v1", "frame_id": "frame-0000"}
        cases = (
            ("both", [], [], "empty_input", "both", [], []),
            ("baseline", [], [record_payload()], "pairing", "pairing",
             [identity], []),
            ("candidate", [record_payload()], [], "pairing", "pairing",
             [], [identity]),
        )
        for (label, baseline, candidate, category, side, missing_baseline,
             missing_candidate) in cases:
            with self.subTest(label=label):
                error = self.assert_cli_error(self.run_cli(baseline, candidate))
                self.assertEqual(error["category"], category)
                self.assertEqual(error["side"], side)
                self.assertEqual(error["baseline_run_id"], "baseline")
                self.assertEqual(error["candidate_run_id"], "candidate")
                self.assertEqual(error["case"], "correctness")
                self.assertEqual(error["line"], None)
                self.assertEqual(error["frame_identity"], None)
                self.assertEqual(error["missing_in_baseline"], missing_baseline)
                self.assertEqual(error["missing_in_candidate"], missing_candidate)
                self.assertEqual(set(error["path"]), {"baseline", "candidate"})
                self.assertTrue(error["message"])

    def test_main_directly_rejects_two_empty_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline, candidate = root / "a.jsonl", root / "b.jsonl"
            baseline.write_text("")
            candidate.write_text("")
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = correctness_main([
                    "--baseline", str(baseline), "--candidate", str(candidate),
                    "--thresholds", str(ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml"),
                    "--baseline-run-id", "direct-a", "--candidate-run-id", "direct-b",
                    "--case", "direct-empty",
                ])
        self.assertEqual(status, 2)
        self.assertEqual(stdout.getvalue(), "")
        error = json.loads(stderr.getvalue())
        self.assertEqual(set(error), CLI_ERROR_FIELDS)
        self.assertEqual(error["category"], "empty_input")
        self.assertEqual(error["side"], "both")
        self.assertEqual(error["baseline_run_id"], "direct-a")
        self.assertEqual(error["candidate_run_id"], "direct-b")
        self.assertEqual(error["case"], "direct-empty")

    def test_argparse_errors_use_the_machine_readable_error_schema(self) -> None:
        commands = (
            [sys.executable, "-m", "runner.correctness",
             "--baseline", "a.jsonl", "--candidate", "b.jsonl"],
            [sys.executable, "-m", "runner.correctness",
             "--baseline", "a.jsonl", "--candidate", "b.jsonl",
             "--thresholds", "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml",
             "--unknown-option"],
        )
        for command in commands:
            with self.subTest(command=command):
                completed = subprocess.run(command, cwd=ROOT, text=True,
                                           capture_output=True, check=False)
                error = self.assert_cli_error(completed)
                self.assertEqual(error["category"], "invocation")
                self.assertEqual(error["side"], "invocation")
                self.assertEqual(error["case"], "correctness")
                self.assertEqual(error["baseline_run_id"], "baseline")
                self.assertEqual(error["candidate_run_id"], "candidate")
                self.assertEqual(error["path"], None)
                self.assertEqual(error["line"], None)
                self.assertEqual(error["frame_identity"], None)
                self.assertEqual(error["missing_in_baseline"], [])
                self.assertEqual(error["missing_in_candidate"], [])
                self.assertTrue(error["message"])

    def test_main_directly_returns_structured_invocation_error(self) -> None:
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = correctness_main(["--unknown-option"])
        self.assertEqual(status, 2)
        self.assertEqual(stdout.getvalue(), "")
        error = json.loads(stderr.getvalue())
        self.assertEqual(set(error), CLI_ERROR_FIELDS)
        self.assertEqual(error["category"], "invocation")
        self.assertEqual(error["side"], "invocation")
        self.assertEqual(error["path"], None)
        self.assertEqual(error["case"], "correctness")
        self.assertEqual(error["baseline_run_id"], "baseline")
        self.assertEqual(error["candidate_run_id"], "candidate")


if __name__ == "__main__":
    unittest.main()
