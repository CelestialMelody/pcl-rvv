"""当前 QEMU/board 共用输入与应用 adapter consumer 合同。

这些测试覆盖正式应用输入、帧选择、board 配对和 QEMU 输出经 adapter 解析比较的路径。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from types import MappingProxyType
import tempfile
from unittest import mock

from runner.app_registry import FrameIdentity, load_app, load_runtime_adapter
from runner.config import resolve_experiment, select_experiment_frames
from runner.consumer import identity_for_mapping, parse_frame_execution, parse_mapping
from runner.execute import RunnerContractError, _parse_process_json
from runner.execute import _resolve_frame_manifest
from scripts.build_support import (
    add_qemu_dataset_root_environment,
    qemu_primary_input_path,
)
from scripts.build_profile import qemu_frame_indices
from scripts.generate_evidence_manifest import build_order_table
from tests.test_correctness import record_payload


ROOT = Path(__file__).resolve().parents[1]
GROUND = "lidar_ground_cluster"
SCAN = "scan_odometry"


class Phase5CLiveConsumerTests(unittest.TestCase):
    def test_qemu_primary_input_supports_source_pcd_and_groundcluster_pcd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "application"
            source_pcd = root / "source.pcd"
            ground_pcd = root / "ground.pcd"
            truth = root / "frame.truth.json"
            for path in (binary, source_pcd, ground_pcd, truth):
                path.write_text("fixture\n", encoding="utf-8")
            source_argv = (
                "qemu-riscv64", "-L", str(root), str(binary),
                "--source-pcd", str(source_pcd), "--target-pcd", str(root / "target.pcd"),
            )
            ground_argv = ("qemu-riscv64", str(binary), "--pcd", str(ground_pcd))
            self.assertEqual(qemu_primary_input_path(source_argv), source_pcd.resolve())
            self.assertEqual(qemu_primary_input_path(ground_argv), ground_pcd.resolve())

    def test_qemu_adds_unset_dataset_root_from_app_fixture_descriptor(self) -> None:
        resolved = resolve_experiment(
            ROOT / "apps/scan_odometry/config/experiments/provided-standard.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=SCAN)
        environment = {"PCL_E2E_DATA_ROOT": str(ROOT)}
        add_qemu_dataset_root_environment(
            environment, resolved, load_app(ROOT, SCAN), ROOT)
        self.assertEqual(
            environment["PCL_RVV_SCAN_ODOMETRY_DATA_ROOT"],
            str((ROOT / "apps/scan_odometry/data/fixtures/synthetic-standard").resolve()),
        )

    def test_shared_frame_manifest_resolves_scan_fixture_without_root_env(self) -> None:
        resolved = resolve_experiment(
            ROOT / "apps/scan_odometry/config/experiments/provided-standard.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=SCAN)
        with mock.patch.dict(os.environ, {"PCL_RVV_SCAN_ODOMETRY_DATA_ROOT": ""}, clear=False):
            manifest, frames = _resolve_frame_manifest(resolved)
        self.assertEqual(
            manifest.resolve(),
            (ROOT / "apps/scan_odometry/data/fixtures/synthetic-standard/frame-manifest.json").resolve(),
        )
        self.assertEqual(frames[0]["mode"], "provided")

    def test_qemu_frame_selection_uses_experiment_case_filter(self) -> None:
        resolved = SimpleNamespace(
            experiment={"evidence": {"qemu_cases": ["correct", "planar"]}}
        )
        frames = (
            {"case_tags": ["correct"]},
            {"case_tags": ["collinear"]},
            {"case_tags": ["planar"]},
        )
        self.assertEqual(qemu_frame_indices(resolved, frames), (0, 2))

    def test_qemu_frame_selection_filters_manifest_mode(self) -> None:
        resolved = SimpleNamespace(
            experiment={"mode": "provided", "evidence": {"qemu_cases": ["correct"]}}
        )
        frames = (
            {"mode": "provided", "case_tags": ["correct"]},
            {"mode": "pcl_icp", "case_tags": ["correct"]},
        )
        self.assertEqual(qemu_frame_indices(resolved, frames), (0,))

    def test_board_frame_selection_partitions_mixed_scan_manifest_by_experiment_mode(self) -> None:
        provided = resolve_experiment(
            ROOT / "apps/scan_odometry/config/experiments/provided-standard.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=SCAN)
        pcl_icp = resolve_experiment(
            ROOT / "apps/scan_odometry/config/experiments/pcl-icp-standard.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=SCAN)
        _manifest, frames = _resolve_frame_manifest(provided)

        provided_frames = select_experiment_frames(provided, frames)
        pcl_icp_frames = select_experiment_frames(pcl_icp, frames)

        self.assertEqual(len(provided_frames), 3)
        self.assertEqual(len(pcl_icp_frames), 3)
        self.assertTrue(all(frame["mode"] == "provided" for frame in provided_frames))
        self.assertTrue(all(frame["mode"] == "pcl_icp" for frame in pcl_icp_frames))
        self.assertEqual(
            {frame["case_tags"][0] for frame in provided_frames},
            {"correct", "dropout", "planar-non-collinear"})
        self.assertEqual(
            {frame["case_tags"][0] for frame in pcl_icp_frames},
            {"correct", "dropout", "planar-non-collinear"})
        self.assertTrue(all(
            frame["case_tags"][0] not in {"outlier", "collinear", "coincident"}
            for frame in provided_frames + pcl_icp_frames))
        self.assertTrue(
            {frame["frame_id"] for frame in provided_frames}.isdisjoint(
                frame["frame_id"] for frame in pcl_icp_frames))

        def order_frame(resolved, frame):
            return {
                "dataset_id": resolved.dataset["dataset_id"],
                "case": resolved.experiment["experiment_id"],
                "frame_id": frame["frame_id"],
            }

        self.assertEqual(
            len(build_order_table([order_frame(provided, frame) for frame in provided_frames])),
            3 * 2)
        self.assertEqual(
            len(build_order_table([order_frame(pcl_icp, frame) for frame in pcl_icp_frames])),
            3 * 2)

        provided_adapter = load_runtime_adapter(ROOT, SCAN)
        provided_adapter.expand_arguments(provided, provided_frames[0])
        pcl_icp_adapter = load_runtime_adapter(ROOT, SCAN)
        pcl_icp_adapter.expand_arguments(pcl_icp, pcl_icp_frames[0])

    def test_qemu_consumer_accepts_frozen_nested_output(self) -> None:
        raw = record_payload()
        resolved = resolve_experiment(
            ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=GROUND)
        adapter = load_runtime_adapter(ROOT, GROUND)

        def freeze(value):
            if isinstance(value, dict):
                return MappingProxyType({key: freeze(item) for key, item in value.items()})
            if isinstance(value, list):
                return tuple(freeze(item) for item in value)
            return value

        frozen = freeze(raw)
        parsed = parse_frame_execution(
            SimpleNamespace(parsed_json=frozen), resolved=resolved, adapter=adapter,
            app_id=GROUND, run_id="frozen-qemu-smoke", side="baseline")
        self.assertEqual(parsed.envelope.identity.frame_id, raw["frame_id"])

    def test_groundcluster_synthetic_paths_use_manifest_root_with_data_env(self) -> None:
        resolved = resolve_experiment(
            ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=GROUND)
        adapter = load_runtime_adapter(ROOT, GROUND)
        manifest, frames = _resolve_frame_manifest(resolved)
        with mock.patch.dict(os.environ, {"PCL_E2E_DATA_ROOT": str(ROOT)}, clear=False):
            argv = adapter.expand_arguments(resolved, frames[0])
        self.assertIn(str(manifest.parent / frames[0]["pcd"]), argv)
        self.assertIn(str(manifest.parent / frames[0]["truth"]), argv)

    def test_qemu_frame_outputs_use_runtime_adapter_and_comparator(self) -> None:
        raw = record_payload()
        resolved = resolve_experiment(
            ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=GROUND)
        adapter = load_runtime_adapter(ROOT, GROUND)
        frame = SimpleNamespace(parsed_json=raw)
        produced = parse_frame_execution(
            frame, resolved=resolved, adapter=adapter, app_id=GROUND,
            run_id="qemu-producer-smoke", side="baseline")
        identity = identity_for_mapping(
            raw, app_id=GROUND, case="synthetic-smoke",
            run_id="qemu-verifier-smoke", side="candidate", mode="synthetic_pcd")
        verified = parse_mapping(raw, adapter=adapter, identity=identity)
        report = adapter.compare_correctness(
            produced, verified, resolved.experiment["correctness"])
        self.assertTrue(report.correctness_pass)
        self.assertEqual(produced.envelope.identity.dataset_id, raw["dataset_id"])
        self.assertEqual(verified.envelope.full_e2e_ms, raw["full_e2e_ms"])

    def test_shared_execute_parser_accepts_scan_phase6a_identity_output(self) -> None:
        from tests.test_phase5b_adapters import ParsedPayloadIdentityTests

        record = ParsedPayloadIdentityTests()._so_record()
        resolved = resolve_experiment(
            ROOT / "apps/scan_odometry/config/experiments/provided-standard.yaml",
            ROOT / "config/builds/baseline.yaml", None, app_id=SCAN)
        raw = _parse_process_json(
            json.dumps(record) + "\n",
            {"frame_id": record["frame_pair_id"],
             "source_sha256": record["source_sha256"]},
            resolved, "correctness", run_id="scan-preview-smoke")
        self.assertEqual(raw["source_frame_id"], "src-000000")


if __name__ == "__main__":
    unittest.main()
