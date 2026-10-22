"""加载项目稳定退出码，并生成层级明确的机器错误。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator


E2E_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = E2E_ROOT / "config/contracts/exit-statuses.yaml"
EXPECTED_EXIT_STATUSES = {
    "success": 0,
    "contract_error": 2,
    "preflight_error": 4,
    "external_command_failure": 5,
    "internal_error": 70,
}
EXPECTED_CAUSE_POLICY = {
    "success": "forbidden",
    "contract_error": "forbidden",
    "preflight_error": "forbidden",
    "external_command_failure": "required",
    "internal_error": "forbidden",
}


def load_exit_status_contract() -> dict[str, Any]:
    value = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    schema = yaml.safe_load(
        (E2E_ROOT / "config/schema/exit-statuses.schema.yaml").read_text(
            encoding="utf-8"))
    Draft202012Validator(schema).validate(value)
    if not isinstance(value, dict) or not isinstance(value.get("statuses"), dict):
        raise RuntimeError("exit status contract has an invalid top level")
    return value


_CONTRACT = load_exit_status_contract()
_LOADED_EXIT_STATUSES = {
    name: int(row["exit_code"])
    for name, row in _CONTRACT["statuses"].items()
}
_LOADED_CAUSE_POLICY = {
    name: str(row["cause_exit_code"])
    for name, row in _CONTRACT["statuses"].items()
}
if (_LOADED_EXIT_STATUSES != EXPECTED_EXIT_STATUSES or
        _LOADED_CAUSE_POLICY != EXPECTED_CAUSE_POLICY):
    raise RuntimeError("exit status contract differs from the project-stable mapping")
EXIT_STATUSES = dict(EXPECTED_EXIT_STATUSES)
_CAUSE_POLICY = dict(EXPECTED_CAUSE_POLICY)


def machine_error(category: str, message: str, *,
                  cause_exit_code: int | None = None) -> dict[str, Any]:
    if category not in EXIT_STATUSES or category == "success":
        raise ValueError(f"unknown error category: {category}")
    policy = _CAUSE_POLICY[category]
    if (policy == "required") != (cause_exit_code is not None):
        raise ValueError(
            f"{category} cause_exit_code policy is {policy}; hierarchy mixing is forbidden")
    if cause_exit_code is not None and (
            isinstance(cause_exit_code, bool) or not isinstance(cause_exit_code, int) or
            cause_exit_code == 0):
        raise ValueError("cause_exit_code must be a non-zero external return value")
    return {
        "status": "error",
        "category": category,
        "exit_code": EXIT_STATUSES[category],
        "cause_exit_code": cause_exit_code,
        "message": message,
    }
