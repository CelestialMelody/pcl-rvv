"""当前 QEMU producer 保存应用输出与本次运行路径的合同。"""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.qemu_evidence import publish_frame_evidence


class QemuOutputPublisherContracts(unittest.TestCase):
    def test_publisher_serializes_frozen_output_and_keeps_run_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact_root = root / "artifacts"
            run_id = "run-001"
            run_directory = artifact_root / "baseline" / run_id
            run_directory.mkdir(parents=True)
            (run_directory / "run-record.json").write_text("{}\n", encoding="utf-8")
            input_path = root / "input.pcd"
            input_path.write_text("pcd\n", encoding="utf-8")
            payload = MappingProxyType({
                "clusters": (MappingProxyType({"size": 3}),),
            })
            record = SimpleNamespace(
                run_id=run_id, run_directory=str(run_directory), binary_path="/build/app")
            frame = SimpleNamespace(
                frame_id="frame-0", source_sha256="d" * 64,
                stdout='{"clusters":[{"size":3}]}\n', parsed_json=payload,
                exit_code=0, cause_exit_code=0, timed_out=False)
            row = publish_frame_evidence(
                artifact_root=artifact_root, side="baseline", record=record,
                frame=frame, input_path=input_path, e2e_root=root,
            )
            output = json.loads((run_directory / "output.json").read_text(encoding="utf-8"))
            self.assertEqual(output["clusters"], [{"size": 3}])
            self.assertEqual(row["source_sha256"], "d" * 64)
            self.assertEqual(row["input_path"], "input.pcd")
            self.assertEqual(row["binary_path"], "/build/app")
            self.assertNotIn("input_sha256", row)
            self.assertNotIn("fingerprint", row)


if __name__ == "__main__":
    unittest.main()
