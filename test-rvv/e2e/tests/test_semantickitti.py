"""SemanticKITTI adapter and configuration contract tests.

The fixture is deliberately tiny and synthetic; no public corpus is downloaded
or interpreted as a performance dataset by these tests.
"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_CONFIG = ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-fixture-v1.yaml"
sys.path.insert(0, str(ROOT))

from runner.config import load_config, resolve_experiment
from runner.execute import (
    RunnerContractError,
    _cpp_arguments,
    _resolve_frame_manifest,
)
from scripts.verify_semantickitti import ValidationError, validate_dataset


def _fixture(root: Path) -> tuple[Path, dict]:
    source = ROOT / "apps/lidar_ground_cluster/data/fixtures/semantickitti-v1"
    shutil.copytree(source, root, dirs_exist_ok=True)
    points = (root / "sequences/00/velodyne/000000.bin").read_bytes()
    labels = (root / "sequences/00/labels/000000.label").read_bytes()
    return root, {
        "point_sha256": hashlib.sha256(points).hexdigest(),
        "label_sha256": hashlib.sha256(labels).hexdigest(),
    }


class SemanticKittiValidatorTest(unittest.TestCase):
    def test_validator_cli_has_a_working_help_entry(self):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts/verify_semantickitti.py"), "--help"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("usage:", completed.stdout)
        self.assertIn("config", completed.stdout)
        self.assertIn("root", completed.stdout)

    def test_tiny_fixture_passes_closed_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root, hashes = _fixture(Path(directory))
            self.assertEqual(validate_dataset(FIXTURE_CONFIG, root), {"frames": 1})
            self.assertEqual(hashes["point_sha256"], "fe730b677e24befda523cefabe7094dcdc6ded7f2d6bb03be30ee02f129c04ea")

    def test_validator_fails_closed_for_root_length_cardinality_hash_and_mapping(self):
        mutations = ("root", "length", "cardinality", "hash", "mapping")
        with tempfile.TemporaryDirectory() as directory:
            root, _ = _fixture(Path(directory))
            for mutation in mutations:
                with self.subTest(mutation=mutation):
                    if mutation == "root":
                        with self.assertRaises(ValidationError):
                            validate_dataset(FIXTURE_CONFIG, root / "missing")
                    elif mutation == "length":
                        (root / "sequences/00/velodyne/000000.bin").write_bytes(b"bad")
                        with self.assertRaises(ValidationError):
                            validate_dataset(FIXTURE_CONFIG, root)
                        _fixture(root)
                    elif mutation == "cardinality":
                        (root / "sequences/00/labels/000000.label").write_bytes(struct.pack("<II", 40, 1) + struct.pack("<I", 2))
                        with self.assertRaises(ValidationError):
                            validate_dataset(FIXTURE_CONFIG, root)
                        _fixture(root)
                    elif mutation == "hash":
                        manifest = json.loads(
                            (root / "frame_manifest.json").read_text())
                        manifest["frames"][0]["point_sha256"] = "0" * 64
                        (root / "frame_manifest.json").write_text(
                            json.dumps(manifest), encoding="utf-8")
                        with self.assertRaises(ValidationError):
                            validate_dataset(FIXTURE_CONFIG, root)
                        _fixture(root)
                    else:
                        config = yaml.safe_load(FIXTURE_CONFIG.read_text())
                        config["label_mapping"]["ground"] = [1]
                        path = root / "bad.yaml"
                        path.write_text(yaml.safe_dump(config), encoding="utf-8")
                        with self.assertRaises(ValidationError):
                            validate_dataset(path, root)

    def test_dataset_and_experiment_configs_declare_partial_instance_truth(self):
        dataset = yaml.safe_load(FIXTURE_CONFIG.read_text())
        experiment = yaml.safe_load((ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml").read_text())
        self.assertEqual(load_config(FIXTURE_CONFIG)["adapter"], "semantickitti")
        self.assertEqual(dataset["truth"], {"semantic": "required", "instance": "partial"})
        self.assertEqual(experiment["truth"], dataset["truth"])
        self.assertEqual(dataset["label_encoding"], {"semantic_mask": 65535, "instance_shift": 16, "instance_nonzero_only": True})
        public = yaml.safe_load(
            (ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml").read_text())
        self.assertNotIn("frames", public)
        self.assertEqual(public["data_availability"], "unavailable")
        self.assertNotEqual(public["dataset_id"], dataset["dataset_id"])
        self.assertNotEqual(public["input_manifest_sha256"],
                            dataset["input_manifest_sha256"])

    def test_public_profile_and_empty_or_non_directory_roots_fail_closed(self):
        resolved = resolve_experiment(
            ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml",
            ROOT / "config/builds/baseline.yaml",
            None,
        )
        with self.assertRaisesRegex(RunnerContractError, "no real manifest"):
            _resolve_frame_manifest(resolved)

        dataset = dict(resolved.dataset)
        dataset["data_availability"] = "available"
        available = replace(resolved, dataset=dataset)
        env_name = str(dataset["root_env_var"])
        with patch.dict(os.environ, {env_name: ""}):
            with self.assertRaisesRegex(RunnerContractError, "is not configured"):
                _resolve_frame_manifest(available)
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "not-a-directory"
            missing.write_text("file", encoding="utf-8")
            with patch.dict(os.environ, {env_name: str(missing)}):
                with self.assertRaisesRegex(RunnerContractError, "is not a directory"):
                    _resolve_frame_manifest(available)

    def test_runner_wires_root_hashes_and_label_mapping_to_cpp(self):
        resolved = resolve_experiment(
            ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml",
            ROOT / "config/builds/baseline.yaml",
            None,
        )
        with tempfile.TemporaryDirectory() as directory:
            root, hashes = _fixture(Path(directory))
            manifest_dir = root / "manifests"
            manifest_dir.mkdir()
            manifest_hash = "a" * 64
            manifest = manifest_dir / "fixed.json"
            manifest.write_text(json.dumps({
                "schema_version": 1,
                "dataset_id": "semantickitti-v1",
                "frame_count": 1,
                "input_manifest_sha256": manifest_hash,
                "frames": [{
                    "frame_id": "00/000000",
                    "point_file": "sequences/00/velodyne/000000.bin",
                    "label_file": "sequences/00/labels/000000.label",
                    "source_sha256": "b" * 64,
                    **hashes,
                }],
            }), encoding="utf-8")
            dataset = dict(resolved.dataset)
            dataset.update({
                "data_availability": "available",
                "frame_manifest": "manifests/fixed.json",
                "input_manifest_sha256": manifest_hash,
            })
            available = replace(
                resolved, dataset=dataset,
                input_manifest_sha256=manifest_hash)
            env_name = str(dataset["root_env_var"])
            with patch.dict(os.environ, {env_name: str(root)}):
                manifest_path, frames = _resolve_frame_manifest(available)
                argv = _cpp_arguments(
                    available, manifest_path, frames[0], "correctness")
            values = dict(zip(argv[::2], argv[1::2]))
            self.assertEqual(values["--adapter"], "semantickitti")
            self.assertEqual(values["--data-root"], str(root.resolve()))
            self.assertEqual(values["--point-sha256"], hashes["point_sha256"])
            self.assertEqual(values["--label-sha256"], hashes["label_sha256"])
            self.assertEqual(values["--ground-labels"], "40")
            self.assertIn("252", values["--obstacle-labels"].split(","))
            self.assertIn("0", values["--ignore-labels"].split(","))
            self.assertEqual(
                values["--pcd"],
                str(root / "sequences/00/velodyne/000000.bin"))


if __name__ == "__main__":
    unittest.main()
