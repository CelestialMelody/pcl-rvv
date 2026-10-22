"""真实 SemanticKITTI 子集准备器的行为合同。

这些测试只使用临时构造的二进制记录，不下载或冒充公开数据。它们验证准备器
输出能被现有 validator 和 runner config resolver 独立消费，并验证原始数据始终只读。
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _subject():
    try:
        return importlib.import_module("scripts.prepare_semantickitti")
    except ModuleNotFoundError as error:
        raise AssertionError("scripts.prepare_semantickitti is not implemented") from error


def _write_frame(root: Path, sequence: str, frame: str,
                 points: list[tuple[float, float, float, float]],
                 labels: list[int]) -> None:
    point_dir = root / f"sequences/{sequence}/velodyne"
    label_dir = root / f"sequences/{sequence}/labels"
    point_dir.mkdir(parents=True, exist_ok=True)
    label_dir.mkdir(parents=True, exist_ok=True)
    (point_dir / f"{frame}.bin").write_bytes(
        b"".join(struct.pack("<ffff", *point) for point in points))
    (label_dir / f"{frame}.label").write_bytes(
        b"".join(struct.pack("<I", label) for label in labels))


def _config_tree(root: Path) -> tuple[Path, Path]:
    config = root / "config"
    config.mkdir()
    (config / "datasets").mkdir()
    (config / "experiments").mkdir()
    dataset = config / "datasets/semantickitti-local.yaml"
    experiment = config / "experiments/semantickitti-local.yaml"
    return dataset, experiment


class PrepareSemanticKittiTest(unittest.TestCase):
    def test_generates_deterministic_manifest_and_resolvable_local_configs(self):
        subject = _subject()
        from runner.config import load_config, resolve_experiment
        from scripts.verify_semantickitti import validate_dataset

        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            data = temp / "dataset"
            _write_frame(data, "00", "000001",
                         [(2.0, 1.0, 0.0, 0.5), (3.0, 1.0, 1.0, 0.25)],
                         [40, (7 << 16) | 10])
            _write_frame(data, "00", "000000",
                         [(0.0, 0.0, 0.0, 1.0), (1.0, 0.0, 1.0, 0.75)],
                         [40, (3 << 16) | 1])
            before = {
                path.relative_to(data).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in data.rglob("*") if path.is_file()
            }
            dataset_config, experiment_config = _config_tree(temp)
            result = subject.prepare_subset(
                root=data,
                frame_ids=("00/000001", "00/000000"),
                manifest_path=data / "manifests/semantickitti-real-subset.json",
                dataset_config_path=dataset_config,
                experiment_config_path=experiment_config,
                dataset_template=ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml",
                experiment_template=ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml",
            )

            manifest = json.loads((data / "manifests/semantickitti-real-subset.json").read_text())
            self.assertEqual([item["frame_id"] for item in manifest["frames"]],
                             ["00/000000", "00/000001"])
            self.assertEqual(manifest["frame_count"], 2)
            self.assertEqual(result["input_manifest_sha256"],
                             "668b792c1fb1ca4770e8fdedbe360c6bf6aedf9a40386a329aecb6cbc5985e83")
            self.assertEqual(validate_dataset(dataset_config, data), {"frames": 2})
            local_dataset = load_config(dataset_config)
            self.assertEqual(local_dataset["data_availability"], "available")
            self.assertEqual(local_dataset["frame_manifest"],
                             "manifests/semantickitti-real-subset.json")
            self.assertEqual(local_dataset["input_manifest_sha256"],
                             result["input_manifest_sha256"])
            resolved = resolve_experiment(
                experiment_config, ROOT / "config/builds/baseline.yaml", None)
            self.assertEqual(resolved.dataset["dataset_id"], "semantickitti-v1")
            self.assertEqual(resolved.input_manifest_sha256,
                             result["input_manifest_sha256"])
            after = {
                path.relative_to(data).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in data.rglob("*") if path.is_file() and "manifests/" not in path.relative_to(data).as_posix()
            }
            self.assertEqual(after, before)

    def test_validator_recomputes_each_frame_combined_source_hash(self):
        subject = _subject()
        from scripts.verify_semantickitti import ValidationError, validate_dataset

        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            data = temp / "dataset"
            _write_frame(data, "00", "000000",
                         [(0.0, 0.0, 0.0, 1.0), (1.0, 0.0, 1.0, 0.75)],
                         [40, (3 << 16) | 1])
            dataset_config, experiment_config = _config_tree(temp)
            manifest_path = data / "manifests/subset.json"
            subject.prepare_subset(
                root=data,
                frame_ids=("00/000000",),
                manifest_path=manifest_path,
                dataset_config_path=dataset_config,
                experiment_config_path=experiment_config,
                dataset_template=ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml",
                experiment_template=ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml",
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["frames"][0]["source_sha256"] = "0" * 64
            manifest_hash = hashlib.sha256(
                (json.dumps({"frames": manifest["frames"]}, sort_keys=True,
                            separators=(",", ":")) + "\n").encode("utf-8")
            ).hexdigest()
            manifest["input_manifest_sha256"] = manifest_hash
            manifest_path.write_text(
                json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
            dataset = yaml.safe_load(dataset_config.read_text(encoding="utf-8"))
            dataset["input_manifest_sha256"] = manifest_hash
            dataset_config.write_text(
                yaml.safe_dump(dataset, sort_keys=False), encoding="utf-8")

            with self.assertRaisesRegex(ValidationError, "combined source SHA-256"):
                validate_dataset(dataset_config, data)

    def test_rejects_malformed_selection_missing_pair_cardinality_nonfinite_and_unknown_label(self):
        subject = _subject()
        cases = ("selection", "missing", "cardinality", "nonfinite", "unknown_label")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "dataset"
                points = [(0.0, 0.0, 0.0, 1.0), (1.0, 1.0, 1.0, 0.5)]
                labels = [40, 10]
                _write_frame(root, "00", "000000", points, labels)
                frame_ids = ("00/000000",)
                if case == "selection":
                    frame_ids = ("../00/000000",)
                elif case == "missing":
                    (root / "sequences/00/labels/000000.label").unlink()
                elif case == "cardinality":
                    (root / "sequences/00/labels/000000.label").write_bytes(struct.pack("<I", 40))
                elif case == "nonfinite":
                    _write_frame(root, "00", "000000",
                                 [(float("nan"), 0.0, 0.0, 1.0)], [40])
                elif case == "unknown_label":
                    _write_frame(root, "00", "000000", points, [40, 999])
                with self.assertRaises(subject.PreparationError):
                    subject.build_manifest(
                        root, frame_ids,
                        ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml")

    def test_rejects_duplicate_frames_and_existing_outputs_without_modifying_them(self):
        subject = _subject()
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            data = temp / "dataset"
            _write_frame(data, "00", "000000", [(0.0, 0.0, 0.0, 1.0)], [40])
            with self.assertRaises(subject.PreparationError):
                subject.build_manifest(
                    data, ("00/000000", "00/000000"),
                    ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml")

            dataset_config, experiment_config = _config_tree(temp)
            manifest = data / "manifests/subset.json"
            manifest.parent.mkdir()
            manifest.write_text("do-not-overwrite\n", encoding="utf-8")
            with self.assertRaises(subject.PreparationError):
                subject.prepare_subset(
                    root=data,
                    frame_ids=("00/000000",),
                    manifest_path=manifest,
                    dataset_config_path=dataset_config,
                    experiment_config_path=experiment_config,
                    dataset_template=ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml",
                    experiment_template=ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml",
                )
            self.assertEqual(manifest.read_text(), "do-not-overwrite\n")
            self.assertFalse(dataset_config.exists())
            self.assertFalse(experiment_config.exists())


if __name__ == "__main__":
    unittest.main()
