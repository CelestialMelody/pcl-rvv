#!/usr/bin/env python3
"""Validate a board collection identifier before any remote command runs."""

from __future__ import annotations

import argparse
import json
import re
import sys

from pathlib import Path


E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from runner.exit_status import machine_error


COLLECTION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_collection_id(value: str) -> None:
    if COLLECTION_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(
            "BOARD_COLLECTION_ID must be 1-128 characters, start with an "
            "alphanumeric character, and contain only letters, digits, '.', '_', or '-'")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("collection_id")
    args = parser.parse_args()
    try:
        validate_collection_id(args.collection_id)
    except ValueError as error:
        payload = machine_error("contract_error", str(error))
        from runner.console_output import emit_error
        emit_error(payload)
        return int(payload["exit_code"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
