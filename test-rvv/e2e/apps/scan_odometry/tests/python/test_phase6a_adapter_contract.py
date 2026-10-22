"""ScanOdometry app-local adapter 的身份透传与失败关闭合同。"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from runner.app_registry import FrameIdentity, load_runtime_adapter

from support_test_case import ScanOdometryTestCase
from test_phase4_output_contract import valid_record


class Phase6AAdapterContractTest(ScanOdometryTestCase):
    def _identity(self, record: dict, *, side: str = "baseline") -> FrameIdentity:
        return FrameIdentity(
            app_id="scan_odometry",
            dataset_id=record["dataset_id"],
            frame_id=record["frame_pair_id"],
            source_sha256=record["source_sha256"],
            case="correct",
            mode=record["mode"],
            run_id=f"phase6a-{side}",
            side=side,
        )

    def _parse(self, record: dict, *, side: str = "baseline"):
        adapter = load_runtime_adapter(self.e2e_root, "scan_odometry")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.jsonl"
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            return adapter.parse_output(path, self._identity(record, side=side))

    @property
    def e2e_root(self) -> Path:
        return Path(__file__).resolve().parents[4]

    def test_real_contract_record_passes_app_local_adapter(self) -> None:
        record = valid_record(mode="provided")
        parsed = self._parse(record)
        self.assertEqual(parsed.app_payload["source_frame_id"], "source-a")
        self.assertEqual(parsed.app_payload["target_frame_id"], "target-a")
        self.assertEqual(parsed.app_payload["source_cloud_sha256"], "1" * 64)
        self.assertEqual(parsed.app_payload["target_cloud_sha256"], "2" * 64)
        self.assertEqual(parsed.app_payload["correspondence_sha256"], "3" * 64)

    def test_missing_or_mutated_identity_field_fails_closed_at_adapter(self) -> None:
        fields = (
            "source_frame_id",
            "target_frame_id",
            "source_cloud_sha256",
            "target_cloud_sha256",
            "correspondence_sha256",
        )
        for field in fields:
            with self.subTest(field=field):
                record = valid_record(mode="provided")
                del record[field]
                with self.assertRaises(Exception):
                    self._parse(record)

                record = valid_record(mode="provided")
                record[field] = "other-value" if field.endswith("frame_id") else "4" * 64
                with self.assertRaises(Exception):
                    self._parse(record)

    def test_provided_arguments_carry_configured_distance_tolerance(self) -> None:
        adapter = load_runtime_adapter(self.e2e_root, "scan_odometry")
        manifest_path = (
            self.e2e_root / "apps/scan_odometry/data/fixtures/synthetic-standard/frame-manifest.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        frame = next(item for item in manifest["frames"] if item["mode"] == "provided")
        resolved = SimpleNamespace(
            dataset={
                "dataset_id": manifest["dataset_id"],
                "root_env_var": "PCL_RVV_SCAN_ODOMETRY_DATA_ROOT",
            },
            experiment={
                "mode": "provided",
                "algorithm": {"distance_tolerance_m2": 1.0e-5},
            },
        )
        argv = adapter.expand_arguments(resolved, frame)
        tolerance_index = argv.index("--distance-tolerance-m2")
        self.assertEqual(argv[tolerance_index + 1], "1e-05")


if __name__ == "__main__":
    import unittest

    unittest.main()
