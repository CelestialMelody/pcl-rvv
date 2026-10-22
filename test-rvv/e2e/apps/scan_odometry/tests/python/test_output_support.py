"""验证严格 JSONL 输入和无真值时的误差空值语义。"""

from __future__ import annotations

from pathlib import Path
import tempfile

from support_test_case import ScanOdometryTestCase
from test_config_contract import IDENTITY
from apps.scan_odometry.runtime import contract_primitives, output_contract


class OutputSupportTest(ScanOdometryTestCase):
    def test_strict_jsonl_accepts_one_object_per_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.jsonl"
            path.write_text('{"frame_pair_id":"pair-a","value":1}\n', encoding="utf-8")
            self.assertEqual(
                output_contract.load_strict_jsonl(path),
                [{"frame_pair_id": "pair-a", "value": 1}],
            )

    def test_strict_jsonl_rejects_duplicate_keys_non_finite_values_and_non_utf8(self) -> None:
        invalid_bytes = [
            b'{"value":1,"value":2}\n',
            b'{"value":NaN}\n',
            b'[1,2,3]\n',
            b'{"value":1}\n\xff',
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.jsonl"
            for payload in invalid_bytes:
                with self.subTest(payload=payload):
                    path.write_bytes(payload)
                    with self.assertRaises(contract_primitives.ContractError):
                        output_contract.load_strict_jsonl(path)

    def test_missing_truth_produces_null_errors_instead_of_zero(self) -> None:
        self.assertEqual(
            output_contract.compute_truth_errors(IDENTITY, None),
            {"rotation_error_rad": None, "translation_error_m": None},
        )

        translated = list(IDENTITY)
        translated[3] = 0.25
        self.assertEqual(
            output_contract.compute_truth_errors(translated, IDENTITY),
            {"rotation_error_rad": 0.0, "translation_error_m": 0.25},
        )


if __name__ == "__main__":
    import unittest

    unittest.main()
