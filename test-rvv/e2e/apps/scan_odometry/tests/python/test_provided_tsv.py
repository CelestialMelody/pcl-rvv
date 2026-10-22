"""验证 provided 模式 TSV 的列、索引、距离单位和最少点数合同。"""

from __future__ import annotations

import math
from pathlib import Path
import tempfile

from support_test_case import ScanOdometryTestCase, write_ascii_pcd
from apps.scan_odometry.runtime import contract_primitives, input_parsing


class ProvidedTsvTest(ScanOdometryTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source_points = [(float(i), float(i % 3), float((i * 2) % 5)) for i in range(20)]
        self.target_points = [(x + 1.0, y - 2.0, z + 0.5) for x, y, z in self.source_points]
        write_ascii_pcd(self.root / "source.pcd", self.source_points)
        write_ascii_pcd(self.root / "target.pcd", self.target_points)
        self.source = input_parsing.load_ascii_xyz_pcd(self.root / "source.pcd")
        self.target = input_parsing.load_ascii_xyz_pcd(self.root / "target.pcd")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def valid_rows(self, count: int = 16) -> list[str]:
        return [f"{i}\t{i}\t5.25" for i in range(count)]

    def parse(self, rows: list[str], tolerance: float = 1e-9):
        path = self.root / "correspondences.tsv"
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return input_parsing.parse_provided_tsv(
            path,
            self.source,
            self.target,
            distance_tolerance_m2=tolerance,
            min_correspondences=16,
        )

    def test_valid_rows_are_parsed_without_rewriting_the_declared_distance(self) -> None:
        rows = self.parse(self.valid_rows())
        self.assertEqual(len(rows), 16)
        self.assertEqual(rows[3], (3, 3, 5.25))

    def test_malformed_or_semantically_invalid_rows_fail_closed(self) -> None:
        cases = {
            "missing column": ["0\t0", *self.valid_rows()[1:]],
            "extra column": ["0\t0\t5.25\textra", *self.valid_rows()[1:]],
            "duplicate query": [*self.valid_rows()[:-1], "14\t15\t5.25"],
            "out of bounds": [*self.valid_rows()[:-1], "99\t15\t5.25"],
            "negative distance": [*self.valid_rows()[:-1], "15\t15\t-1"],
            "non-finite distance": [*self.valid_rows()[:-1], "15\t15\tnan"],
            "distance mismatch": [*self.valid_rows()[:-1], "15\t15\t5.5"],
            "too few": self.valid_rows(15),
        }
        for label, rows in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(contract_primitives.ContractError):
                    self.parse(rows)

    def test_non_utf8_file_is_rejected(self) -> None:
        path = self.root / "correspondences.tsv"
        path.write_bytes(b"0\t0\t5.25\n\xff")
        with self.assertRaisesRegex(contract_primitives.ContractError, "UTF-8"):
            input_parsing.parse_provided_tsv(
                path,
                self.source,
                self.target,
                distance_tolerance_m2=1e-9,
                min_correspondences=16,
            )


if __name__ == "__main__":
    import unittest

    unittest.main()
