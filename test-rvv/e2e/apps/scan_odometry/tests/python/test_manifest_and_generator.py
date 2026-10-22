"""验证确定性 fixture、frame-pair manifest 和身份哈希。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile

from support_test_case import APP_ROOT, ScanOdometryTestCase
from apps.scan_odometry.runtime import (
    config_schema,
    contract_primitives,
    fixture_generator,
    frame_manifest,
    input_parsing,
)


class ManifestAndGeneratorTest(ScanOdometryTestCase):
    def test_bundle_partitions_two_independent_six_case_mode_identities(self) -> None:
        bundle = config_schema.load_contract_bundle(
            APP_ROOT / "config/datasets/synthetic-standard.yaml",
            [
                APP_ROOT / "config/experiments/provided-standard.yaml",
                APP_ROOT / "config/experiments/pcl-icp-standard.yaml",
            ],
            APP_ROOT / "config/field-consumers.yaml",
            dataset_root=APP_ROOT / "data/fixtures/synthetic-standard",
        )
        identities = bundle["frame_identities_by_mode"]
        self.assertEqual(set(identities), {"provided", "pcl_icp"})
        self.assertEqual(len(identities["provided"]), 6)
        self.assertEqual(len(identities["pcl_icp"]), 6)
        self.assertEqual(
            {identity["case"] for identity in identities["provided"]},
            {"correct", "outlier", "dropout", "planar-non-collinear", "collinear", "coincident"},
        )
        self.assertEqual(
            {identity["case"] for identity in identities["pcl_icp"]},
            {"correct", "outlier", "dropout", "planar-non-collinear", "collinear", "coincident"},
        )
        self.assertTrue(
            {identity["frame_pair_id"] for identity in identities["provided"]}.isdisjoint(
                {identity["frame_pair_id"] for identity in identities["pcl_icp"]}
            )
        )
        self.assertTrue(
            {identity["source_sha256"] for identity in identities["provided"]}.isdisjoint(
                {identity["source_sha256"] for identity in identities["pcl_icp"]}
            )
        )

    def test_repository_manifest_and_provided_inputs_are_valid(self) -> None:
        dataset = self.dataset_config()
        manifest_path = APP_ROOT / "data/fixtures/synthetic-standard/frame-manifest.json"
        manifest = frame_manifest.load_frame_manifest(manifest_path, dataset, manifest_path.parent)
        self.assertEqual(len(manifest["frames"]), 12)
        self.assertEqual(
            {tuple(frame["case_tags"]) for frame in manifest["frames"]},
            {
                ("correct",),
                ("outlier",),
                ("dropout",),
                ("planar-non-collinear",),
                ("collinear",),
                ("coincident",),
            },
        )
        self.assertEqual({frame["mode"] for frame in manifest["frames"]}, {"provided", "pcl_icp"})

        provided = self.experiment_config("provided")["algorithm"]
        for frame in manifest["frames"]:
            if frame["mode"] != "provided":
                continue
            source = input_parsing.load_ascii_xyz_pcd(manifest_path.parent / frame["source_pcd"])
            target = input_parsing.load_ascii_xyz_pcd(manifest_path.parent / frame["target_pcd"])
            rows = input_parsing.parse_provided_tsv(
                manifest_path.parent / frame["correspondence_tsv"],
                source,
                target,
                distance_tolerance_m2=provided["distance_tolerance_m2"],
                min_correspondences=provided["min_correspondences"],
            )
            self.assertGreaterEqual(len(rows), 16)

    def test_source_sha_uses_the_frozen_canonical_json_formula(self) -> None:
        entry = {
            "dataset_id": "dataset-a",
            "frame_pair_id": "dataset-a:0:source-a->target-a",
            "mode": "provided",
            "source_frame_id": "source-a",
            "target_frame_id": "target-a",
            "source_cloud_sha256": "1" * 64,
            "target_cloud_sha256": "2" * 64,
            "correspondence_sha256": "3" * 64,
        }
        self.assertEqual(
            frame_manifest.derive_source_sha256(entry),
            "dbcfdeca930f30736c371f32bc6332c7dcbc77d228f63620854134bcc5088ae3",
        )

    def test_manifest_rejects_duplicate_ids_sequence_gaps_canonical_mismatch_and_mode_leak(self) -> None:
        dataset = self.dataset_config()
        root = APP_ROOT / "data/fixtures/synthetic-standard"
        source = json.loads((root / "frame-manifest.json").read_text(encoding="utf-8"))

        mutations = []
        duplicate = deepcopy(source)
        duplicate["frames"][1]["frame_pair_id"] = duplicate["frames"][0]["frame_pair_id"]
        mutations.append((duplicate, "frame_pair_id"))

        gap = deepcopy(source)
        gap["frames"][1]["sequence_index"] = 99
        mutations.append((gap, "sequence_index"))

        canonical = deepcopy(source)
        canonical["frames"][0]["source_sha256"] = "0" * 64
        mutations.append((canonical, "canonical pair identity"))

        leak = deepcopy(source)
        icp = next(item for item in leak["frames"] if item["mode"] == "pcl_icp")
        icp["correspondence_tsv"] = "correspondences/forbidden.tsv"
        icp["correspondence_sha256"] = "0" * 64
        mutations.append((leak, "pcl_icp"))

        for manifest, message in mutations:
            with self.subTest(message=message):
                with self.assertRaisesRegex(contract_primitives.ContractError, message):
                    frame_manifest.validate_frame_manifest_mapping(manifest, dataset, root)

    def test_generator_is_byte_deterministic_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as first_dir, tempfile.TemporaryDirectory() as second_dir:
            first = Path(first_dir) / "dataset"
            second = Path(second_dir) / "dataset"
            first_manifest = fixture_generator.generate_synthetic_dataset(first, seed=20260920)
            second_manifest = fixture_generator.generate_synthetic_dataset(second, seed=20260920)

            first_files = {
                path.relative_to(first).as_posix(): path.read_bytes()
                for path in first.rglob("*")
                if path.is_file()
            }
            second_files = {
                path.relative_to(second).as_posix(): path.read_bytes()
                for path in second.rglob("*")
                if path.is_file()
            }
            self.assertEqual(first_files, second_files)
            self.assertEqual(first_manifest["input_manifest_sha256"], second_manifest["input_manifest_sha256"])

            repository_root = APP_ROOT / "data/fixtures/synthetic-standard"
            repository_files = {
                path.relative_to(repository_root).as_posix(): path.read_bytes()
                for path in repository_root.rglob("*")
                if path.is_file()
            }
            self.assertEqual(first_files, repository_files)

            with self.assertRaisesRegex(contract_primitives.ContractError, "refuses to overwrite"):
                fixture_generator.generate_synthetic_dataset(first, seed=20260920)

    def test_ascii_pcd_rejects_inconsistent_size_count_width_and_height(self) -> None:
        repository = APP_ROOT / "data/fixtures/synthetic-standard/clouds/correct-source.pcd"
        original = repository.read_text(encoding="utf-8")
        mutations = {
            "SIZE": original.replace("SIZE 4 4 4", "SIZE 8 4 4", 1),
            "COUNT": original.replace("COUNT 1 1 1", "COUNT 1 2 1", 1),
            "WIDTH": original.replace("WIDTH 20", "WIDTH 19", 1),
            "HEIGHT": original.replace("HEIGHT 1", "HEIGHT 2", 1),
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.pcd"
            for label, text in mutations.items():
                with self.subTest(label=label):
                    path.write_text(text, encoding="utf-8")
                    with self.assertRaisesRegex(contract_primitives.ContractError, label):
                        input_parsing.load_ascii_xyz_pcd(path)


if __name__ == "__main__":
    import unittest

    unittest.main()
