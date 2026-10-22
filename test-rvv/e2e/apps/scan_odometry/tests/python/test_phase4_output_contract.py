"""Phase 4 机器 JSONL 字段合同测试。

覆盖：字段集合冻结、非 estimated 时两个 MSE 字段必须为 null、A+B 唯一性、两种计时视图各自闭合，
以及应用不得自报 `hit` / `serialization_ms` / `outer_wall_clock_ms`。
"""

from __future__ import annotations

from copy import deepcopy

from support_test_case import ScanOdometryTestCase
from test_config_contract import IDENTITY
from apps.scan_odometry.runtime import contract_primitives, output_contract


def valid_record(status: str = "estimated", mode: str = "pcl_icp") -> dict:
    """构造一条满足 Phase 4 合同的记录，供各用例按需破坏。"""

    estimated = status == "estimated"
    provided = mode == "provided"
    return {
        "dataset_id": "scan-odometry-synthetic-standard",
        "frame_pair_id": "scan-odometry-synthetic-standard:0:source-a->target-a",
        "sequence_index": 0,
        "source_frame_id": "source-a",
        "target_frame_id": "target-a",
        "source_cloud_sha256": "1" * 64,
        "target_cloud_sha256": "2" * 64,
        "correspondence_sha256": "3" * 64 if provided else None,
        "source_sha256": (
            "1f69feeb67aea2a086eb3ac9dd739ffbb6c0d535440db19248310014fe470a8a"
            if provided
            else "8409009c26c5cbce929d34644eacb440a03c91d618939011bc5a26103ba29129"
        ),
        "target_sha256": "2" * 64,
        "mode": mode,
        "status": status,
        "error_code": "none" if estimated else "max_iterations_reached",
        "eligible": True,
        "search_call_attempted": True,
        "call_attempted": estimated,
        "converged": estimated,
        "correspondence_count": 20,
        "iteration_count": 2,
        "source_transform_call_count": 3,
        "estimated_pose": list(IDENTITY) if estimated else None,
        "mean_squared_residual_m2": 1e-12 if estimated else None,
        "last_search_mean_squared_distance_m2": 4e-2 if estimated else None,
        "rotation_error_rad": None,
        "translation_error_m": None,
        "io_ms": 0.4,
        "full_e2e_ms": 3.3,
        "registration_total_ms": 2.0,
        "stage_ms": {
            "load_decode_ms": 0.3,
            "validate_prepare_ms": 0.2,
            "correspondence_build_ms": 1.5,
            "rigid_svd_ms": 0.5,
            "source_transform_ms": 0.1,
            "residual_quality_ms": 0.1,
            "orchestration_ms": 0.2,
        },
        "attribution_ms": {"pcl_call_ms": 2.0, "app_bookkeeping_ms": 0.9},
    }


class Phase4OutputContractTest(ScanOdometryTestCase):
    def test_valid_estimated_record_passes(self) -> None:
        self.assertEqual(
            output_contract.validate_phase4_output_record(valid_record()), valid_record()
        )

    def test_non_estimated_status_requires_null_mse_fields(self) -> None:
        for status in (
            "invalid_input",
            "insufficient_correspondences",
            "degenerate",
            "max_iterations_reached",
        ):
            with self.subTest(status=status):
                self.assertEqual(
                    output_contract.validate_phase4_output_record(valid_record(status))["status"],
                    status,
                )

    def test_unknown_mode_and_status_are_rejected(self) -> None:
        for field, value in (("mode", "ordered_fixture"), ("status", "mystery")):
            with self.subTest(field=field):
                record = valid_record()
                record[field] = value
                with self.assertRaises(contract_primitives.ContractError):
                    output_contract.validate_phase4_output_record(record)

    def test_result_value_semantics_are_rejected_when_inconsistent(self) -> None:
        cases = []

        missing_pose = valid_record()
        missing_pose["estimated_pose"] = None
        cases.append(missing_pose)

        bad_mse = valid_record()
        bad_mse["mean_squared_residual_m2"] = -1.0
        cases.append(bad_mse)

        bad_last_mse = valid_record()
        bad_last_mse["last_search_mean_squared_distance_m2"] = float("inf")
        cases.append(bad_last_mse)

        pcl_not_converged = valid_record()
        pcl_not_converged["converged"] = False
        cases.append(pcl_not_converged)

        bad_truth = valid_record()
        bad_truth["rotation_error_rad"] = -0.01
        bad_truth["translation_error_m"] = 0.02
        cases.append(bad_truth)

        nonfinite_truth = valid_record()
        nonfinite_truth["rotation_error_rad"] = float("nan")
        nonfinite_truth["translation_error_m"] = 0.02
        cases.append(nonfinite_truth)

        for record in cases:
            with self.subTest(record=record):
                with self.assertRaises(contract_primitives.ContractError):
                    output_contract.validate_phase4_output_record(record)

    def test_zero_mse_on_failure_is_rejected(self) -> None:
        # 这正是本次小修要锁定的语义：默认 0.0 不能冒充“零残差完美拟合”。
        for field in (
            "mean_squared_residual_m2",
            "last_search_mean_squared_distance_m2",
            "estimated_pose",
        ):
            with self.subTest(field=field):
                record = valid_record("degenerate")
                record[field] = 0.0 if field != "estimated_pose" else list(IDENTITY)
                with self.assertRaises(contract_primitives.ContractError):
                    output_contract.validate_phase4_output_record(record)

    def test_missing_or_extra_fields_are_rejected(self) -> None:
        record = valid_record()
        del record["frame_pair_id"]
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(record)

        extra = valid_record()
        extra["unexpected_field"] = 1
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(extra)

    def test_missing_identity_fields_fail_closed(self) -> None:
        for field in (
            "source_frame_id",
            "target_frame_id",
            "source_cloud_sha256",
            "target_cloud_sha256",
            "correspondence_sha256",
        ):
            with self.subTest(field=field):
                record = valid_record()
                del record[field]
                with self.assertRaisesRegex(contract_primitives.ContractError, field):
                    output_contract.validate_phase4_output_record(record)

    def test_identity_member_mutation_fails_canonical_pair_validation(self) -> None:
        for field, value in (
            ("source_frame_id", "other-source"),
            ("target_frame_id", "other-target"),
            ("source_cloud_sha256", "4" * 64),
            ("target_cloud_sha256", "5" * 64),
            ("correspondence_sha256", "6" * 64),
        ):
            with self.subTest(field=field):
                record = valid_record(mode="provided")
                record[field] = value
                with self.assertRaisesRegex(contract_primitives.ContractError, "canonical|target_sha256"):
                    output_contract.validate_phase4_output_record(record)

    def test_pcl_icp_requires_explicit_null_correspondence_identity(self) -> None:
        record = valid_record()
        record["correspondence_sha256"] = "3" * 64
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(record)

    def test_provided_requires_correspondence_identity_sha(self) -> None:
        record = valid_record(mode="provided")
        record["correspondence_sha256"] = None
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(record)

    def test_forbidden_self_reported_fields_are_rejected(self) -> None:
        for field in ("hit", "serialization_ms", "outer_wall_clock_ms"):
            with self.subTest(field=field):
                record = valid_record()
                record[field] = 0.5
                with self.assertRaises(contract_primitives.ContractError):
                    output_contract.validate_phase4_output_record(record)

    def test_registration_total_must_equal_a_plus_b(self) -> None:
        record = valid_record()
        record["registration_total_ms"] = 9.0
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(record)

    def test_both_timing_views_must_close_independently(self) -> None:
        broken_stage = valid_record()
        broken_stage["stage_ms"]["orchestration_ms"] = 50.0
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(broken_stage)

        broken_attribution = valid_record()
        broken_attribution["attribution_ms"]["app_bookkeeping_ms"] = 50.0
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(broken_attribution)

    def test_stage_and_attribution_field_sets_are_frozen(self) -> None:
        record = valid_record()
        record["stage_ms"]["io_ms"] = 0.1  # 公共区间不得重复出现在视图内
        with self.assertRaises(contract_primitives.ContractError):
            output_contract.validate_phase4_output_record(record)

    def test_negative_and_non_finite_timing_are_rejected(self) -> None:
        for value in (-1.0, float("nan"), float("inf")):
            with self.subTest(value=value):
                record = valid_record()
                record["stage_ms"]["rigid_svd_ms"] = value
                with self.assertRaises(contract_primitives.ContractError):
                    output_contract.validate_phase4_output_record(record)

    def test_validator_does_not_mutate_input(self) -> None:
        record = valid_record()
        snapshot = deepcopy(record)
        output_contract.validate_phase4_output_record(record)
        self.assertEqual(record, snapshot)


if __name__ == "__main__":
    import unittest

    unittest.main()
