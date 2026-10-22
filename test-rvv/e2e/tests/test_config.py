"""配置解析、不可变模型和运行清单合同测试。"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml
from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runner.config import load_config, resolve_experiment
from runner.manifest import write_manifest
from runner.models import TruthAvailability, TruthCapability


HEX_64 = "a" * 64


def _write_yaml(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, sort_keys=True), encoding="utf-8")
    return path


def _dataset_config() -> dict[str, object]:
    return {
        "schema_version": 1,
        "config_type": "dataset",
        "dataset_id": "fixture-v1",
        "adapter": "synthetic_pcd",
        "version": "1.0",
        "root_env_var": "PCL_E2E_DATA_ROOT",
        "frame_manifest": "manifests/fixture.json",
        "input_manifest_sha256": HEX_64,
        "hash_policy": "sha256",
        "truth": {"semantic": "required", "instance": "required"},
        "generator": {
            "version": "synthetic-generator-v1",
            "seed": 12345,
            "profile": "smoke",
            "scene_families": ["ground", "box", "outlier"],
        },
    }


def _experiment_config() -> dict[str, object]:
    return {
        "schema_version": 1,
        "config_type": "experiment",
        "experiment_id": "fixture-smoke",
        "dataset_config": "datasets/fixture-v1.yaml",
        "profile": "smoke",
        "truth": {"semantic": "required", "instance": "required"},
        "algorithm": {
            "roi": {
                "min_x": -20.0,
                "max_x": 20.0,
                "min_y": -20.0,
                "max_y": 20.0,
                "min_z": -3.0,
                "max_z": 5.0,
            },
            "voxel_grid": {"leaf_size": 0.2},
            "sac": {
                "model": "plane",
                "method": "ransac",
                "distance_threshold": 0.15,
                "max_iterations": 100,
                "seed_policy": "pcl_fixed_12345",
            },
            "clustering": {
                "tolerance": 0.5,
                "min_size": 3,
                "max_size": 10000,
            },
        },
        "correctness": {
            "ground_jaccard_min": 0.999,
            "plane_angle_max_rad": 0.0001,
            "plane_offset_max_m": 0.001,
            "cluster_count_delta_max": 1,
            "cluster_iou_min": 0.99,
            "centroid_error_max_m": 0.001,
        },
    }


class SchemaValidationTest(unittest.TestCase):
    def test_all_public_schema_and_profiles_load(self):
        for path in sorted((ROOT / "config/schema").glob("*.schema.yaml")):
            with self.subTest(path=path.name):
                self.assertIsInstance(yaml.safe_load(path.read_text(encoding="utf-8")), dict)

        for directory in ("builds", "boards"):
            for path in sorted((ROOT / f"config/{directory}").glob("*.yaml")):
                with self.subTest(path=path.name):
                    self.assertIsInstance(load_config(path), dict)

    def test_two_main_build_profiles_freeze_expected_vectorization_layers(self):
        expected = {
            "baseline": (False, True, True),
            "rvv": (True, True, True),
        }
        actual = {}
        for path in sorted((ROOT / "config/builds").glob("*.yaml")):
            config = load_config(path)
            actual[config["build_id"]] = (
                config["pcl_explicit_rvv"],
                config["eigen_rvv"],
                config["compiler_auto_vectorization"],
            )
        self.assertEqual(actual, expected)

        baseline = load_config(ROOT / "config/builds/baseline.yaml")
        candidate = load_config(ROOT / "config/builds/rvv.yaml")
        for field in ("eigen_rvv", "compiler_auto_vectorization", "isa", "abi"):
            self.assertEqual(baseline[field], candidate[field], field)
        self.assertNotEqual(
            baseline["pcl_explicit_rvv"], candidate["pcl_explicit_rvv"]
        )

    def test_dataset_requires_dataset_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            invalid = _dataset_config()
            del invalid["dataset_id"]
            path = _write_yaml(root / "datasets/invalid.yaml", invalid)
            with self.assertRaises(ValidationError):
                load_config(path)

    def test_config_type_must_match_its_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            misplaced = _write_yaml(root / "builds/dataset.yaml", _dataset_config())
            with self.assertRaisesRegex(ValueError, "config_type"):
                load_config(misplaced)

    def test_truth_rejects_unknown_availability(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            invalid = _dataset_config()
            invalid["truth"] = {"semantic": "sometimes", "instance": "required"}
            path = _write_yaml(root / "datasets/invalid.yaml", invalid)
            with self.assertRaises(ValidationError):
                load_config(path)

    def test_dataset_adapter_combinations_are_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)

            missing_generator = _dataset_config()
            del missing_generator["generator"]
            path = _write_yaml(root / "datasets/missing-generator.yaml", missing_generator)
            with self.assertRaises(ValidationError):
                load_config(path)

            semantic = _dataset_config()
            semantic.update(
                {
                    "adapter": "semantickitti",
                    "data_availability": "available",
                    "truth": {"semantic": "required", "instance": "required"},
                    "label_mapping": {"ground": [40], "obstacle": [1], "ignore": [0]},
                    "label_encoding": {
                        "semantic_mask": 65535,
                        "instance_shift": 16,
                        "instance_nonzero_only": True,
                    },
                    "license": {
                        "name": "SemanticKITTI",
                        "notice_url": "https://example.invalid/license",
                    },
                }
            )
            path = _write_yaml(root / "datasets/semantic-bad-truth.yaml", semantic)
            with self.assertRaises(ValidationError):
                load_config(path)

            semantic["truth"] = {"semantic": "required", "instance": "partial"}
            semantic.pop("generator")
            path = _write_yaml(root / "datasets/semantic.yaml", semantic)
            self.assertEqual(load_config(path)["adapter"], "semantickitti")

            semantic["generator"] = _dataset_config()["generator"]
            path = _write_yaml(root / "datasets/semantic-mixed.yaml", semantic)
            with self.assertRaises(ValidationError):
                load_config(path)

            synthetic_mixed = _dataset_config()
            synthetic_mixed["label_mapping"] = {"ground": [40], "obstacle": [1], "ignore": [0]}
            path = _write_yaml(root / "datasets/synthetic-mixed.yaml", synthetic_mixed)
            with self.assertRaises(ValidationError):
                load_config(path)

    def test_build_roles_and_board_environment_fields_are_closed(self):
        baseline = yaml.safe_load(
            (ROOT / "config/builds/baseline.yaml").read_text(encoding="utf-8")
        )
        baseline["pcl_explicit_rvv"] = True
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            with self.assertRaises(ValidationError):
                load_config(_write_yaml(root / "builds/bad-baseline.yaml", baseline))

            board = yaml.safe_load(
                (ROOT / "config/boards/milkv-jupiter.yaml").read_text(encoding="utf-8")
            )
            board["environment_fields"] = ["taskset", "governor"]
            with self.assertRaises(ValidationError):
                load_config(_write_yaml(root / "boards/bad-fields.yaml", board))

    def test_nonfinite_numbers_and_reversed_ranges_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            dataset = _write_yaml(root / "datasets/fixture-v1.yaml", _dataset_config())

            nan_experiment = _experiment_config()
            nan_experiment["algorithm"]["voxel_grid"]["leaf_size"] = float("nan")
            path = _write_yaml(root / "experiments/nan.yaml", nan_experiment)
            with self.assertRaises(ValueError):
                load_config(path)

            inf_experiment = _experiment_config()
            inf_experiment["algorithm"]["roi"]["max_z"] = float("inf")
            path = _write_yaml(root / "experiments/inf.yaml", inf_experiment)
            with self.assertRaises(ValueError):
                load_config(path)

            reverse_roi = _experiment_config()
            reverse_roi["algorithm"]["roi"]["min_x"] = 5.0
            reverse_roi["algorithm"]["roi"]["max_x"] = 1.0
            path = _write_yaml(root / "experiments/reverse-roi.yaml", reverse_roi)
            with self.assertRaises(ValueError):
                load_config(path)

            reverse_cluster = _experiment_config()
            reverse_cluster["algorithm"]["clustering"]["min_size"] = 8
            reverse_cluster["algorithm"]["clustering"]["max_size"] = 3
            path = _write_yaml(root / "experiments/reverse-cluster.yaml", reverse_cluster)
            with self.assertRaises(ValueError):
                load_config(path)

    def test_build_requires_explicit_pcl_rvv_state(self):
        invalid = yaml.safe_load(
            (ROOT / "config/builds/baseline.yaml").read_text(encoding="utf-8")
        )
        del invalid["pcl_explicit_rvv"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            path = _write_yaml(root / "builds/invalid.yaml", invalid)
            with self.assertRaises(ValidationError):
                load_config(path)

    def test_board_repetitions_are_fixed_at_twenty(self):
        invalid = yaml.safe_load(
            (ROOT / "config/boards/milkv-jupiter.yaml").read_text(encoding="utf-8")
        )
        invalid["repetitions"] = 19
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            path = _write_yaml(root / "boards/invalid.yaml", invalid)
            with self.assertRaises(ValidationError):
                load_config(path)

    def test_unknown_fields_and_public_absolute_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "config"
            self._copy_schemas(root)
            unknown = _dataset_config()
            unknown["surprise"] = True
            unknown_path = _write_yaml(root / "datasets/unknown.yaml", unknown)
            with self.assertRaises(ValidationError):
                load_config(unknown_path)

            private_path = _dataset_config()
            private_path["frame_manifest"] = "/" + "home/private/frames.json"
            private_path = _write_yaml(root / "datasets/private.yaml", private_path)
            with self.assertRaises(ValidationError):
                load_config(private_path)

            traversal = _experiment_config()
            traversal["dataset_config"] = "../datasets/fixture-v1.yaml"
            traversal_path = _write_yaml(root / "experiments/traversal.yaml", traversal)
            with self.assertRaises(ValidationError):
                load_config(traversal_path)

    @staticmethod
    def _copy_schemas(config_root: Path) -> None:
        schema_root = config_root / "schema"
        schema_root.mkdir(parents=True, exist_ok=True)
        # dataset/experiment schema 由真实 app-local RuntimeAdapter 提供；临时配置树只
        # 复制仍属于共享 harness 的 schema，避免测试重新建立根级旧 schema 真相源。
        for name in ("board.schema.yaml", "build.schema.yaml",
                     "exit-statuses.schema.yaml", "pcl-module-set.schema.yaml"):
            source = ROOT / "config/schema" / name
            (schema_root / name).write_text(
                source.read_text(encoding="utf-8"), encoding="utf-8"
            )


class ResolutionTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name) / "config"
        SchemaValidationTest._copy_schemas(self.root)
        self.dataset_path = _write_yaml(
            self.root / "datasets/fixture-v1.yaml", _dataset_config()
        )
        self.experiment_path = _write_yaml(
            self.root / "experiments/fixture.yaml", _experiment_config()
        )
        self.build_path = ROOT / "config/builds/baseline.yaml"
        self.board_path = ROOT / "config/boards/milkv-jupiter.yaml"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_resolve_expands_defaults_truth_and_declared_env_names(self):
        resolved = resolve_experiment(
            self.experiment_path, self.build_path, self.board_path
        )

        self.assertEqual(
            resolved.truth,
            TruthCapability(
                TruthAvailability.REQUIRED, TruthAvailability.REQUIRED
            ),
        )
        self.assertEqual(resolved.input_manifest_sha256, HEX_64)
        self.assertEqual(resolved.board["vlen"], 256)
        self.assertEqual(resolved.board["warmup"], 3)
        self.assertEqual(resolved.board["repetitions"], 20)
        self.assertEqual(
            resolved.board["bootstrap"],
            {"confidence": 0.95, "samples": 1000, "unit": "frame"},
        )
        self.assertEqual(
            resolved.experiment["timing"],
            {"compute_only": True, "full_e2e": True},
        )
        self.assertEqual(
            resolved.declared_environment_variables,
            (
                "PCL_E2E_BASELINE_BINARY",
                "PCL_E2E_BASELINE_INSTALL",
                "PCL_E2E_DATA_ROOT",
                "PCL_RVV_BOARD_HOST",
                "PCL_RVV_BOARD_REMOTE_PATH",
                "PCL_RVV_BOARD_USER",
            ),
        )
        self.assertRegex(resolved.config_sha256, r"^[0-9a-f]{64}$")

    def test_resolved_model_is_deeply_immutable_and_serializes_truth(self):
        resolved = resolve_experiment(self.experiment_path, self.build_path, None)
        with self.assertRaises(FrozenInstanceError):
            resolved.config_sha256 = "0" * 64
        with self.assertRaises(TypeError):
            resolved.experiment["profile"] = "stress"

        serialized = resolved.to_dict()
        self.assertEqual(
            serialized["truth"],
            {"semantic": "required", "instance": "required"},
        )

    def test_config_hash_is_normalized_and_changes_with_configuration(self):
        first = resolve_experiment(self.experiment_path, self.build_path, None)
        reordered = _experiment_config()
        reordered["experiment_id"] = reordered.pop("experiment_id")
        self.experiment_path.write_text(
            yaml.safe_dump(reordered, sort_keys=False), encoding="utf-8"
        )
        second = resolve_experiment(self.experiment_path, self.build_path, None)
        self.assertEqual(first.config_sha256, second.config_sha256)

        changed = _experiment_config()
        changed["profile"] = "standard"
        _write_yaml(self.experiment_path, changed)
        third = resolve_experiment(self.experiment_path, self.build_path, None)
        self.assertNotEqual(first.config_sha256, third.config_sha256)

    def test_truth_mismatch_and_nonfixed_sac_policy_fail(self):
        invalid = _experiment_config()
        invalid["truth"] = {"semantic": "optional", "instance": "required"}
        _write_yaml(self.experiment_path, invalid)
        with self.assertRaisesRegex(ValueError, "truth"):
            resolve_experiment(self.experiment_path, self.build_path, None)

        invalid = _experiment_config()
        invalid["algorithm"]["sac"]["seed_policy"] = "custom_seed"
        _write_yaml(self.experiment_path, invalid)
        with self.assertRaises(ValidationError):
            resolve_experiment(self.experiment_path, self.build_path, None)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        base = Path(self.temporary_directory.name)
        config_root = base / "config"
        SchemaValidationTest._copy_schemas(config_root)
        dataset_path = _write_yaml(
            config_root / "datasets/fixture-v1.yaml", _dataset_config()
        )
        self.experiment_path = _write_yaml(
            config_root / "experiments/fixture.yaml", _experiment_config()
        )
        self.resolved = resolve_experiment(
            self.experiment_path, ROOT / "config/builds/baseline.yaml", None
        )
        self.run_root = base / "runs"
        self.binary = base / "lidar_ground_cluster"
        self.binary.write_bytes(b"binary-fixture")
        self.binary.chmod(0o755)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_manifest_records_run_inputs_and_refuses_overwrite(self):
        runtime = {"invocation_id": "fixed-run", "mode": "qemu",
                   "frame_ids": ["frame-0"]}
        run_dir = write_manifest(
            self.resolved, self.run_root, [self.binary], runtime_identity=runtime,
            app_id="lidar_ground_cluster")
        manifest_path = run_dir / "manifest.json"
        resolved_path = run_dir / "resolved-config.yaml"
        self.assertTrue(manifest_path.is_file())
        self.assertTrue(resolved_path.is_file())

        raw_json = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(raw_json)
        self.assertEqual(
            raw_json,
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        )
        self.assertEqual(run_dir.name, manifest["run_id"])
        self.assertEqual(manifest["app_id"], "lidar_ground_cluster")
        self.assertEqual(manifest["runtime"], runtime)
        self.assertEqual(manifest["config_sha256"], self.resolved.config_sha256)
        self.assertEqual(manifest["input_manifest_sha256"], HEX_64)
        self.assertEqual(manifest["binary_paths"], [str(self.binary.resolve())])
        self.assertNotIn("source", manifest)
        self.assertNotIn("build_identity", manifest)
        self.assertNotIn("binary_sha256", json.dumps(manifest))
        self.assertNotIn("build_manifest_sha256", json.dumps(manifest))
        self.assertEqual(
            yaml.safe_load(resolved_path.read_text(encoding="utf-8")),
            self.resolved.to_dict(),
        )

        with self.assertRaises(FileExistsError):
            write_manifest(self.resolved, self.run_root, [self.binary],
                           runtime_identity=runtime, app_id="lidar_ground_cluster")
        self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), manifest)

    def test_publish_failure_removes_temporary_run_directory(self):
        self.run_root.mkdir(parents=True)
        with mock.patch(
            "runner.manifest._rename_noreplace",
            side_effect=OSError("injected publish failure"),
        ):
            with self.assertRaisesRegex(OSError, "injected publish failure"):
                write_manifest(self.resolved, self.run_root, [self.binary])

        self.assertEqual(list(self.run_root.iterdir()), [])

    def test_late_empty_or_nonempty_directory_is_not_replaced(self):
        for contents in (None, b"occupied"):
            with self.subTest(contents=contents):
                with tempfile.TemporaryDirectory() as directory:
                    run_root = Path(directory) / "runs"
                    run_root.mkdir(parents=True)
                    import runner.manifest as manifest_module
                    original = manifest_module._rename_noreplace

                    def create_target_then_publish(source: Path, target: Path):
                        target.mkdir()
                        if contents is not None:
                            (target / "old").write_bytes(contents)
                        return original(source, target)

                    with mock.patch.object(
                        manifest_module,
                        "_rename_noreplace",
                        create_target_then_publish,
                    ):
                        with self.assertRaises(FileExistsError):
                            write_manifest(self.resolved, run_root, [self.binary])
                    targets = [path for path in run_root.iterdir() if path.is_dir()]
                    self.assertEqual(len(targets), 1)
                    if contents is None:
                        self.assertEqual(list(targets[0].iterdir()), [])
                    else:
                        self.assertEqual((targets[0] / "old").read_bytes(), contents)

    def test_same_run_id_active_writer_lock_fails_without_staging(self):
        self.run_root.mkdir(parents=True)
        with mock.patch("runner.manifest.os.open", side_effect=FileExistsError):
            with self.assertRaisesRegex(FileExistsError, "already being published"):
                write_manifest(self.resolved, self.run_root, [self.binary])
        self.assertEqual(list(self.run_root.iterdir()), [])

    def test_staging_creation_failure_removes_publish_lock(self):
        self.run_root.mkdir(parents=True)
        with mock.patch(
            "runner.manifest.tempfile.mkdtemp",
            side_effect=OSError("injected staging failure"),
        ):
            with self.assertRaisesRegex(OSError, "injected staging failure"):
                write_manifest(self.resolved, self.run_root, [self.binary])

        self.assertEqual(list(self.run_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
