"""自建点云生成器和帧清单的可复现性验收。

测试只使用临时目录，不把生成数据写入仓库。它验证生成器的字节稳定性、有限值
注入位置、逐点真值覆盖、帧清单拒绝规则，以及配置解析接口。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import math
import struct
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runner.config import load_config, resolve_experiment
from scripts.generate_synthetic import PROFILES, SCENE_FAMILIES, dataset_id_for_profile, generate_dataset
from scripts.make_frame_manifest import ManifestError, make_frame_manifest


def _tree_hash(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _finite_positions(truth_path: Path) -> list[int]:
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    return [index for index, item in enumerate(truth["points"]) if not item["finite"]]


class SyntheticGeneratorTest(unittest.TestCase):
    def test_same_seed_profile_is_byte_and_manifest_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first"
            second = root / "second"
            manifest_a = generate_dataset(20260904, "smoke", first)
            manifest_b = generate_dataset(20260904, "smoke", second)
            self.assertEqual(_tree_hash(first), _tree_hash(second))
            self.assertEqual(manifest_a.to_dict(), manifest_b.to_dict())
            self.assertEqual(manifest_a.manifest_sha256, manifest_b.manifest_sha256)
            self.assertEqual(manifest_a.frame_count, 5)
            for frame in manifest_a.frames:
                truth = json.loads((first / frame.truth).read_text(encoding="utf-8"))
                self.assertEqual(len(truth["points"]), frame.point_count)
                self.assertEqual(_finite_positions(first / frame.truth), list(frame.nonfinite_indices))
                payload_offset = pcd_header_end = (first / frame.pcd).read_bytes().index(b"DATA binary\n") + len(b"DATA binary\n")
                raw_points = (first / frame.pcd).read_bytes()[payload_offset:]
                actual_nonfinite = [
                    index
                    for index, offset in enumerate(range(0, len(raw_points), 16))
                    if not all(math.isfinite(value) for value in struct.unpack_from("<ffff", raw_points, offset))
                ]
                self.assertEqual(actual_nonfinite, list(frame.nonfinite_indices))
                self.assertEqual(set(frame.scene_families), set(SCENE_FAMILIES))
            manifest_payload = json.loads((first / "frame_manifest.json").read_text(encoding="utf-8"))
            expected = manifest_payload["manifest_sha256"]
            unsigned = dict(manifest_payload)
            unsigned.pop("manifest_sha256")
            unsigned.pop("input_manifest_sha256")
            canonical = (json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
            self.assertEqual(hashlib.sha256(canonical).hexdigest(), expected)
            pcd = (first / manifest_a.frames[0].pcd).read_bytes()
            self.assertIn(b"DATA binary\n", pcd)
            payload = pcd[pcd.index(b"DATA binary\n") + len(b"DATA binary\n"):]
            first_point = struct.unpack_from("<ffff", payload)
            self.assertTrue(all(math.isfinite(value) for value in first_point))

    def test_different_seed_changes_source_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = generate_dataset(1, "smoke", root / "first")
            second = generate_dataset(2, "smoke", root / "second")
            self.assertNotEqual(first.source_sha256, second.source_sha256)

    def test_profiles_have_fixed_frame_counts_ranges_and_scene_coverage(self):
        expected_counts = {"smoke": 5, "standard": 30, "stress": 100}
        required = {
            "horizontal_ground",
            "sloped_ground",
            "mild_undulation",
            "box",
            "cylinder",
            "vehicle",
            "sparse_target",
            "outlier",
            "duplicate",
            "nonfinite",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for profile, count in expected_counts.items():
                with self.subTest(profile=profile):
                    output = root / profile
                    manifest = generate_dataset(20260904, profile, output)
                    spec = PROFILES[profile]
                    self.assertEqual(manifest.frame_count, count)
                    self.assertEqual(manifest.dataset_id, dataset_id_for_profile(profile))
                    self.assertGreaterEqual(manifest.min_points, spec["min_points"])
                    self.assertLessEqual(manifest.max_points, spec["max_points"])
                    self.assertEqual(manifest.scene_families, tuple(sorted(required)))
                    self.assertTrue(all(spec["obstacle_density_min"] <= frame.obstacle_density <= spec["obstacle_density_max"] for frame in manifest.frames))

    def test_manifest_rebuild_and_rejects_missing_extra_or_duplicate_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = Path(directory) / "data"
            generated = generate_dataset(7, "smoke", output)
            rebuilt = make_frame_manifest(output)
            self.assertEqual(generated.to_dict(), rebuilt.to_dict())

            missing = output / generated.frames[-1].pcd
            missing.unlink()
            with self.assertRaises(ManifestError):
                make_frame_manifest(output)

            # 成对删除最后一帧也必须失败，而不是被当成合法的短序列。
            fresh_missing = root / "fresh-missing"
            generate_dataset(7, "smoke", fresh_missing)
            (fresh_missing / "frames/frame-0004.pcd").unlink()
            (fresh_missing / "truth/frame-0004.truth.json").unlink()
            with self.assertRaises(ManifestError):
                make_frame_manifest(fresh_missing)

            generate_dataset(7, "smoke", output / "fresh")
            extra = output / "fresh" / "frames" / "frame-extra.pcd"
            extra.write_bytes(b"extra")
            with self.assertRaises(ManifestError):
                make_frame_manifest(extra.parent.parent)

    def test_configs_load_and_resolve_without_private_values(self):
        dataset = ROOT / "apps/lidar_ground_cluster/config/datasets/synthetic-v1.yaml"
        self.assertEqual(load_config(dataset)["adapter"], "synthetic_pcd")
        for path in sorted((ROOT / "config/experiments").glob("synthetic-*.yaml")):
            with self.subTest(path=path.name):
                config = load_config(path)
                self.assertEqual(config["profile"], path.stem.removeprefix("synthetic-"))
                private_markers = "/" + r"home/|192\." + r"168\.|10\.\d+\."
                self.assertNotRegex(path.read_text(encoding="utf-8"), private_markers)
                resolved = resolve_experiment(path, ROOT / "config/builds/baseline.yaml", ROOT / "config/boards/milkv-jupiter.yaml")
                self.assertEqual(resolved.truth.semantic.value, "required")
                self.assertEqual(resolved.truth.instance.value, "required")
                self.assertEqual(resolved.dataset["generator"]["profile"], config["profile"])
                self.assertEqual(resolved.dataset["dataset_id"], dataset_id_for_profile(config["profile"]))

    def test_resolve_rejects_experiment_dataset_profile_mismatch(self):
        source = ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-standard.yaml"
        experiment = yaml.safe_load(source.read_text(encoding="utf-8"))
        experiment["profile"] = "stress"
        temporary = ROOT / "apps/lidar_ground_cluster/config/experiments/.synthetic-profile-mismatch.yaml"
        try:
            temporary.write_text(yaml.safe_dump(experiment, sort_keys=True), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "profile"):
                resolve_experiment(temporary, ROOT / "config/builds/baseline.yaml", ROOT / "config/boards/milkv-jupiter.yaml")
        finally:
            temporary.unlink(missing_ok=True)

        dataset_source = ROOT / "apps/lidar_ground_cluster/config/datasets/synthetic-standard.yaml"
        dataset = yaml.safe_load(dataset_source.read_text(encoding="utf-8"))
        dataset["dataset_id"] = "synthetic-v1"
        dataset_temp = ROOT / "apps/lidar_ground_cluster/config/datasets/.synthetic-id-mismatch.yaml"
        experiment_temp = ROOT / "apps/lidar_ground_cluster/config/experiments/.synthetic-id-mismatch.yaml"
        experiment = yaml.safe_load((ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-standard.yaml").read_text(encoding="utf-8"))
        experiment["dataset_config"] = "datasets/.synthetic-id-mismatch.yaml"
        try:
            dataset_temp.write_text(yaml.safe_dump(dataset, sort_keys=True), encoding="utf-8")
            experiment_temp.write_text(yaml.safe_dump(experiment, sort_keys=True), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "dataset_id"):
                resolve_experiment(experiment_temp, ROOT / "config/builds/baseline.yaml", ROOT / "config/boards/milkv-jupiter.yaml")
        finally:
            dataset_temp.unlink(missing_ok=True)
            experiment_temp.unlink(missing_ok=True)

    def test_pcd_mutations_are_rejected(self):
        mutations = ("prefix", "duplicate_fields", "trailing_junk")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "data"
                generated = generate_dataset(11, "smoke", output)
                target = output / generated.frames[0].pcd
                raw = target.read_bytes()
                if mutation == "prefix":
                    raw = b"JUNK\n" + raw
                elif mutation == "duplicate_fields":
                    raw = raw.replace(b"FIELDS x y z intensity\n", b"FIELDS x y z intensity\nFIELDS x y z intensity\n", 1)
                else:
                    raw += b"trailing-junk"
                target.write_bytes(raw)
                with self.assertRaises(ManifestError):
                    make_frame_manifest(output)

    def test_truth_and_metadata_schema_mutations_are_rejected(self):
        mutations = ("metadata_profile", "missing_generator", "bad_label", "bad_instance", "bad_point_count")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "data"
                generated = generate_dataset(12, "smoke", output)
                if mutation == "metadata_profile":
                    metadata_path = output / "dataset_metadata.json"
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    metadata["profile"] = "bogus"
                    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
                else:
                    truth_path = output / generated.frames[0].truth
                    truth = json.loads(truth_path.read_text(encoding="utf-8"))
                    if mutation == "missing_generator":
                        truth.pop("generator_version")
                    elif mutation == "bad_label":
                        truth["points"][0]["ground_label"] = 99
                        truth["ground_label"][0] = 99
                    elif mutation == "bad_instance":
                        truth["points"][0]["instance_id"] = "one"
                        truth["instance_id"][0] = "one"
                    else:
                        truth["point_count"] = 0
                    truth_path.write_text(json.dumps(truth), encoding="utf-8")
                with self.assertRaises(ManifestError):
                    make_frame_manifest(output)

    def test_generation_failure_cleans_staging_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "data"
            original = __import__("scripts.generate_synthetic", fromlist=["_write_frame"])._write_frame
            calls = 0

            def fail_on_second(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("injected frame write failure")
                return original(*args, **kwargs)

            with mock.patch("scripts.generate_synthetic._write_frame", side_effect=fail_on_second):
                with self.assertRaises(OSError):
                    generate_dataset(13, "smoke", output)
            self.assertFalse(output.exists())
            self.assertEqual(generate_dataset(13, "smoke", output).frame_count, 5)

    def test_generator_never_creates_build_or_raw_log_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "data"
            generate_dataset(3, "smoke", output)
            names = {path.name for path in output.rglob("*") if path.is_file()}
            self.assertFalse(any("build" in name.lower() or "log" in name.lower() for name in names))


if __name__ == "__main__":
    unittest.main()
