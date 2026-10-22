"""两个真实应用 RuntimeAdapter 与当前 app-local 输出身份合同测试。

本文件做什么：覆盖真实 adapter 加载、业务模式校验、五字段身份透传和失败映射。

不审计 runtime 文件集合、静态导入图或结果摘要。测试不调用 PCL、QEMU、SSH 或板卡。
"""

from __future__ import annotations

from dataclasses import fields
import sys
import tempfile
import unittest
from pathlib import Path



ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import app_registry as registry  # noqa: E402
from runner.app_registry import (  # noqa: E402
    AdapterContractError,
    BoardInvocation,
    CommonFrameEnvelope,
    FrameIdentity,
    ParsedAppOutput,
    RuntimeAdapter,
    SchemaContract,
    load_app,
    load_runtime_adapter,
)
from tests.test_correctness import record_payload  # noqa: E402


GROUNDCLUSTER = "lidar_ground_cluster"
SCAN = "scan_odometry"


class RealAdapterLoadTests(unittest.TestCase):
    """两个真实 adapter 必须加载并通过 ABI 校验。"""

    def test_both_real_adapters_load(self) -> None:
        for app_id in (GROUNDCLUSTER, SCAN):
            with self.subTest(app_id=app_id):
                self.assertEqual(load_app(ROOT, app_id).schema_version, 4)
                adapter = load_runtime_adapter(ROOT, app_id)
                self.assertIsInstance(adapter, RuntimeAdapter)
                self.assertEqual(adapter.app_id, app_id)
                self.assertEqual(
                    adapter.module_name, f"pcl_e2e_app_{app_id}_runtime_adapter")
                for name in registry.ADAPTER_CALLABLE_NAMES:
                    self.assertTrue(callable(getattr(adapter, name)))

    def test_schema_provider_returns_schema_under_app_schema_directory(self) -> None:
        for app_id in (GROUNDCLUSTER, SCAN):
            for config_type in ("dataset", "experiment"):
                with self.subTest(app_id=app_id, config_type=config_type):
                    adapter = load_runtime_adapter(ROOT, app_id)
                    contract = adapter.schema_provider(config_type)
                    self.assertIsInstance(contract, SchemaContract)
                    self.assertEqual(contract.config_type, config_type)
                    schema_dir = load_app(ROOT, app_id).app_root(ROOT) / "config/schema"
                    self.assertEqual(contract.schema_path.resolve().parent,
                                     schema_dir.resolve())

    def test_shared_dataclasses_carry_no_application_specific_fields(self) -> None:
        """共享 ABI 不得包含 ROI/SAC/clustering/ICP/pose 等应用专属字段。"""

        forbidden = ("roi", "sac", "cluster", "voxel", "ground", "obstacle",
                     "correspondence", "icp", "pose", "centroid", "plane")
        for cls in (SchemaContract, FrameIdentity, CommonFrameEnvelope,
                    ParsedAppOutput, BoardInvocation):
            with self.subTest(dataclass=cls.__name__):
                names = [field.name.lower() for field in fields(cls)]
                for name in names:
                    for token in forbidden:
                        self.assertNotIn(token, name,
                                         f"{cls.__name__}.{name} leaks {token!r}")

    def test_mode_is_application_specific_and_not_a_shared_enum(self) -> None:
        """共享 ABI 只要求 mode 非空；应用模式域由各 adapter 自校。"""

        self.assertFalse(hasattr(registry, "_FRAME_MODES"))
        identity = FrameIdentity(
            app_id=GROUNDCLUSTER, dataset_id="ds", frame_id="f0",
            source_sha256="a" * 64, case="case-0", mode="synthetic_pcd",
            run_id="run-0", side="baseline")
        self.assertEqual(identity.mode, "synthetic_pcd")
        with self.assertRaises(AdapterContractError):
            FrameIdentity(
                app_id=SCAN, dataset_id="ds", frame_id="f0", source_sha256="a" * 64,
                case="case-0", mode="", run_id="run-0", side="baseline")

    def test_scan_odometry_rejects_unknown_mode(self) -> None:
        """ScanOdometry 自己校验 provided|pcl_icp。"""

        adapter = load_runtime_adapter(ROOT, SCAN)

        class Fake:
            experiment = {"mode": "synthetic_pcd"}

        with self.assertRaises(AdapterContractError):
            adapter.expand_arguments(Fake(), {
                "frame_id": "f0", "source_sha256": "a" * 64})

    def test_groundcluster_rejects_unknown_adapter_mode(self) -> None:
        """GroundCluster 自己校验 synthetic_pcd|semantickitti。"""

        adapter = load_runtime_adapter(ROOT, GROUNDCLUSTER)

        class Fake:
            dataset = {"adapter": "provided"}

        with self.assertRaises(AdapterContractError):
            adapter.expand_arguments(Fake(), {
                "frame_id": "f0", "source_sha256": "a" * 64})


class ParsedPayloadIdentityTests(unittest.TestCase):
    """真实 `parse_output` 的身份与 payload 合同（Phase 5B review 补齐）。

    用**真实 adapter** 与真实 validator 认可的 JSONL 记录锁定两条边界：

    1. adapter 不得用 `identity.frame_id` 或硬编码 `None` 伪造输出未携带的身份字段；
    2. 输出记录的 dataset_id / mode / source_sha256 必须与传入 `FrameIdentity` 一致。

    五个 payload 身份字段由 C++ 输出，app-local validator 验证 canonical pair identity，
    adapter 逐字段透传；本类锁定缺失、变异、identity mismatch 和真实透传行为。
    """

    _SO_STAGE = (
        "load_decode_ms", "validate_prepare_ms", "correspondence_build_ms", "rigid_svd_ms",
        "source_transform_ms", "residual_quality_ms", "orchestration_ms",
    )
    # 应用输出必须携带的五个真实身份字段。
    _PHASE6_IDENTITY_FIELDS = (
        "source_frame_id", "target_frame_id", "source_cloud_sha256",
        "target_cloud_sha256", "correspondence_sha256",
    )

    def _so_record(self, **overrides) -> dict:
        stage = {name: 1.0 for name in self._SO_STAGE}
        stage["correspondence_build_ms"] = 1.0
        stage["rigid_svd_ms"] = 2.0
        stage["orchestration_ms"] = 2.0
        record = {
            "dataset_id": "scan-odometry-synthetic-standard",
            "frame_pair_id": "scan-odometry-synthetic-standard:0:src-000000->tgt-000001",
            "sequence_index": 0,
            "source_sha256": "248483c2b01c890c9df5bc3f9a15b503f1d922abf799ae07b9132dc7ac3362d6",
            "target_sha256": "2" * 64,
            "source_frame_id": "src-000000",
            "target_frame_id": "tgt-000001",
            "source_cloud_sha256": "1" * 64,
            "target_cloud_sha256": "2" * 64,
            "correspondence_sha256": "3" * 64,
            "mode": "provided",
            "status": "estimated",
            "error_code": "none",
            "eligible": True,
            "search_call_attempted": False,
            "call_attempted": True,
            "converged": True,
            "correspondence_count": 20,
            "iteration_count": 0,
            "source_transform_call_count": 1,
            "estimated_pose": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
            "mean_squared_residual_m2": 1.0e-6,
            "last_search_mean_squared_distance_m2": 1.0e-6,
            "rotation_error_rad": 0.0,
            "translation_error_m": 0.0,
            "io_ms": 1.0,
            "full_e2e_ms": 10.0,
            "registration_total_ms": 3.0,
            "stage_ms": stage,
            "attribution_ms": {"pcl_call_ms": 3.0, "app_bookkeeping_ms": 6.0},
        }
        record.update(overrides)
        return record

    def _write(self, directory: str, record: dict, name: str = "stdout.jsonl") -> Path:
        import json

        path = Path(directory) / name
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        return path

    def _identity(self, record: dict, **overrides) -> FrameIdentity:
        values = {
            "app_id": SCAN,
            "dataset_id": record["dataset_id"],
            "frame_id": record["frame_pair_id"],
            "source_sha256": record["source_sha256"],
            "case": "correct",
            "mode": record["mode"],
            "run_id": "run-0",
            "side": "baseline",
        }
        values.update(overrides)
        return FrameIdentity(**values)

    def test_scan_odometry_does_not_fabricate_absent_output_fields(self) -> None:
        """缺任一应用拥有身份字段必须失败关闭，而不是被 identity.frame_id 填充。"""

        adapter = load_runtime_adapter(ROOT, SCAN)
        record = self._so_record()
        del record["source_frame_id"]
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, record)
            with self.assertRaisesRegex(AdapterContractError, "source_frame_id"):
                adapter.parse_output(path, self._identity(record))

    def test_phase6_output_contract_accepts_real_identity_fields(self) -> None:
        """Phase 6A 的真实五字段由 app-local output contract 接受。"""

        from apps.scan_odometry.runtime import output_contract

        adapter = load_runtime_adapter(ROOT, SCAN)
        record = self._so_record()
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, record)
            parsed = adapter.parse_output(path, self._identity(record))
        output_contract.validate_phase4_output_record(record)
        self.assertEqual(parsed.app_payload["source_frame_id"], "src-000000")

    def test_scan_odometry_passes_fields_through_once_contract_allows_them(self) -> None:
        """真实 Phase 6A validator 合同下，adapter 必须逐字段透传。"""

        import json

        adapter = load_runtime_adapter(ROOT, SCAN)
        record = self._so_record(
            source_frame_id="src-000000",
            target_frame_id="tgt-000001",
            source_cloud_sha256="1" * 64,
            target_cloud_sha256="2" * 64,
            correspondence_sha256="3" * 64,
        )
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(directory, record)
            parsed = adapter.parse_output(path, self._identity(record))
            on_disk = json.loads(path.read_text(encoding="utf-8"))
        payload = parsed.app_payload
        self.assertEqual(payload["source_frame_id"], "src-000000")
        self.assertEqual(payload["target_frame_id"], "tgt-000001")
        self.assertEqual(payload["source_cloud_sha256"], "1" * 64)
        self.assertEqual(payload["target_cloud_sha256"], "2" * 64)
        self.assertEqual(payload["correspondence_sha256"], "3" * 64)
        self.assertEqual(on_disk["mode"], "provided")

    def test_scan_odometry_rejects_identity_mismatch(self) -> None:
        """记录 dataset_id / mode / source_sha256 与 FrameIdentity 不一致必须失败关闭。"""

        adapter = load_runtime_adapter(ROOT, SCAN)
        cases = {
            "dataset_id": {"dataset_id": "other-dataset"},
            "mode": {"mode": "pcl_icp"},
            "source_sha256": {"source_sha256": "d" * 64},
        }
        for label, overrides in cases.items():
            with self.subTest(field=label):
                record = self._so_record()
                identity = self._identity(record, **overrides)
                with tempfile.TemporaryDirectory() as directory:
                    path = self._write(directory, record, f"{label}.jsonl")
                    with self.assertRaisesRegex(AdapterContractError, "identity"):
                        adapter.parse_output(path, identity)

    def test_groundcluster_rejects_identity_mismatch(self) -> None:
        """GroundCluster parser 校验 dataset_id/frame_id/source_sha256。"""

        adapter = load_runtime_adapter(ROOT, GROUNDCLUSTER)
        record = record_payload()
        identity = FrameIdentity(
            app_id=GROUNDCLUSTER, dataset_id=record["dataset_id"],
            frame_id=record["frame_id"], source_sha256=record["source_sha256"],
            case="correct", mode="synthetic_pcd", run_id="run-0", side="baseline")
        with tempfile.TemporaryDirectory() as directory:
            stable = self._write(directory, record)
            parsed = adapter.parse_output(stable, identity)
            self.assertEqual(parsed.envelope.identity, identity)
            for label, field in (("dataset_id", "dataset_id"), ("frame_id", "frame_id"),
                                 ("source_sha256", "source_sha256")):
                with self.subTest(field=label):
                    mutated = dict(record)
                    mutated[field] = ("e" * 64) if field == "source_sha256" else "mismatch"
                    path = self._write(directory, mutated, f"{label}.jsonl")
                    with self.assertRaisesRegex(AdapterContractError, "identity"):
                        adapter.parse_output(path, identity)


if __name__ == "__main__":
    unittest.main()
