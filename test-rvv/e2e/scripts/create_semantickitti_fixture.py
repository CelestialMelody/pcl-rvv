"""Generate the checked-in SemanticKITTI fixture from fixed little-endian records."""

from __future__ import annotations

from pathlib import Path
import struct


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "data/fixtures/semantickitti-v1/sequences/00"


def main() -> None:
    (FIXTURE / "velodyne").mkdir(parents=True, exist_ok=True)
    (FIXTURE / "labels").mkdir(exist_ok=True)
    (FIXTURE / "velodyne/000000.bin").write_bytes(
        struct.pack("<ffffffff", 1.0, 2.0, 3.0, 0.5, 4.0, 5.0, 6.0, 0.25)
    )
    (FIXTURE / "labels/000000.label").write_bytes(
        struct.pack("<II", 40, (7 << 16) | 1)
    )


if __name__ == "__main__":
    main()
