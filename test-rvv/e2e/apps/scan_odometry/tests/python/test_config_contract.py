"""验证 Phase 1 配置、字段登记和刚体位姿合同。"""

from __future__ import annotations

from copy import deepcopy
import math
from pathlib import Path
import tempfile

import yaml

from support_test_case import APP_ROOT, ScanOdometryTestCase
from apps.scan_odometry.runtime import config_schema, contract_primitives


IDENTITY = [
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
]


class ConfigContractTest(ScanOdometryTestCase):
    def test_repository_configs_and_field_registry_are_valid(self) -> None:
        bundle = config_schema.load_contract_bundle(
            APP_ROOT / "config/datasets/synthetic-standard.yaml",
            [
                APP_ROOT / "config/experiments/provided-standard.yaml",
                APP_ROOT / "config/experiments/pcl-icp-standard.yaml",
            ],
            APP_ROOT / "config/field-consumers.yaml",
            dataset_root=APP_ROOT / "data/fixtures/synthetic-standard",
        )
        self.assertEqual(bundle["dataset"]["dataset_id"], "scan-odometry-synthetic-standard")
        self.assertEqual([item["mode"] for item in bundle["experiments"]], ["provided", "pcl_icp"])
        self.assertEqual(bundle["manifest"]["frame_count"], 12)

    def test_missing_leaf_unknown_field_and_non_finite_are_contract_errors(self) -> None:
        cases = []

        missing = self.dataset_config()
        del missing["generator"]["seed"]
        cases.append((missing, "dataset", "seed"))

        unknown = self.experiment_config("provided")
        unknown["algorithm"]["mystery"] = 1
        cases.append((unknown, "experiment", "mystery"))

        non_finite = self.experiment_config("pcl_icp")
        non_finite["algorithm"]["max_correspondence_distance_m"] = math.inf
        cases.append((non_finite, "experiment", "non-finite"))

        for value, config_type, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(contract_primitives.ContractError, message):
                    config_schema.validate_config_mapping(value, config_type)

    def test_mode_specific_algorithm_fields_cannot_leak_between_modes(self) -> None:
        provided = self.experiment_config("provided")
        provided["algorithm"]["max_iterations"] = 10
        with self.assertRaises(contract_primitives.ContractError):
            config_schema.validate_config_mapping(provided, "experiment")

        pcl_icp = self.experiment_config("pcl_icp")
        pcl_icp["algorithm"]["distance_validation"] = "recompute_and_compare"
        with self.assertRaises(contract_primitives.ContractError):
            config_schema.validate_config_mapping(pcl_icp, "experiment")

    def test_path_escape_and_unconsumed_registry_entry_are_rejected(self) -> None:
        dataset = self.dataset_config()
        dataset["frame_manifest"] = "../outside.json"
        with self.assertRaisesRegex(contract_primitives.ContractError, "frame_manifest"):
            config_schema.validate_config_mapping(dataset, "dataset")

        registry = self.load_yaml("config/field-consumers.yaml")
        registry["fields"][0]["consumer"] = []
        with self.assertRaisesRegex(contract_primitives.ContractError, "consumer"):
            config_schema.validate_field_consumers_mapping(registry)

    def test_registry_path_that_does_not_name_a_config_leaf_is_rejected(self) -> None:
        registry = self.load_yaml("config/field-consumers.yaml")
        registry["fields"][-1]["path"] = "experiment.output.nonexistent"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "field-consumers.yaml"
            path.write_text(yaml.safe_dump(registry, allow_unicode=True), encoding="utf-8")
            with self.assertRaisesRegex(contract_primitives.ContractError, "does not exist"):
                config_schema.load_contract_bundle(
                    APP_ROOT / "config/datasets/synthetic-standard.yaml",
                    [
                        APP_ROOT / "config/experiments/provided-standard.yaml",
                        APP_ROOT / "config/experiments/pcl-icp-standard.yaml",
                    ],
                    path,
                    dataset_root=APP_ROOT / "data/fixtures/synthetic-standard",
                )

    def test_pose_validator_accepts_only_flat_finite_rigid_matrices(self) -> None:
        self.assertEqual(contract_primitives.validate_pose(IDENTITY, "initial_pose"), tuple(IDENTITY))
        self.assertIsNone(contract_primitives.validate_pose(None, "truth_pose", allow_null=True))

        invalid = {
            "nested": [[1.0, 0.0], [0.0, 1.0]],
            "short": IDENTITY[:-1],
            "boolean": [True, *IDENTITY[1:]],
            "nan": [math.nan, *IDENTITY[1:]],
            "last_row": [*IDENTITY[:12], 0.0, 0.0, 0.01, 1.0],
            "non_orthogonal": [2.0, *IDENTITY[1:]],
            "reflection": [-1.0, *IDENTITY[1:]],
            "null_initial": None,
        }
        for label, value in invalid.items():
            with self.subTest(label=label):
                with self.assertRaises(contract_primitives.ContractError):
                    contract_primitives.validate_pose(value, "initial_pose")

    def test_result_pose_nullability_depends_on_result_status(self) -> None:
        self.assertEqual(
            contract_primitives.validate_result_pose("estimated", IDENTITY), tuple(IDENTITY)
        )
        self.assertIsNone(contract_primitives.validate_result_pose("degenerate", None))
        with self.assertRaises(contract_primitives.ContractError):
            contract_primitives.validate_result_pose("estimated", None)
        with self.assertRaises(contract_primitives.ContractError):
            contract_primitives.validate_result_pose("invalid_input", IDENTITY)


if __name__ == "__main__":
    import unittest

    unittest.main()
