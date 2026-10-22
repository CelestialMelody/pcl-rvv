"""保存 QEMU correctness 的逐帧 stdout、业务输出和运行记录。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

try:
    from .build_support import BuildContractError, atomic_write_bytes_new, atomic_write_new
except ImportError:
    from build_support import BuildContractError, atomic_write_bytes_new, atomic_write_new


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def prepare_artifact_root(summary_path: Path) -> tuple[str, Path]:
    """创建与 summary 同级的专用输出目录，不覆盖已有 run 或 artifact。"""

    summary_path = Path(summary_path)
    if summary_path.exists() or summary_path.is_symlink():
        raise BuildContractError(f"refusing to overwrite existing QEMU summary: {summary_path}")
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    relative = f"{summary_path.stem}.artifacts"
    root = summary_path.parent / relative
    try:
        root.mkdir(parents=False, exist_ok=False)
    except FileExistsError as error:
        raise BuildContractError(
            f"refusing to reuse existing QEMU artifact directory: {root}") from error
    return relative, root


def publish_frame_evidence(
    *, artifact_root: Path, side: str, record: Any, frame: Any,
    input_path: Path, e2e_root: Path,
) -> dict[str, Any]:
    """发布本次运行的原始输出和路径，不对 binary、输入或输出做哈希认证。"""

    if side not in {"baseline", "candidate"}:
        raise BuildContractError("QEMU evidence side is invalid")
    run_id = str(record.run_id)
    source_directory = Path(record.run_directory)
    destination = artifact_root / side / run_id
    if (destination.resolve() != source_directory.resolve() or
            not destination.is_dir()):
        raise BuildContractError("QEMU run directory does not belong to this output root")
    run_record = destination / "run-record.json"
    if not run_record.is_file() or run_record.is_symlink():
        raise BuildContractError("QEMU run record was not written")
    try:
        input_relative = Path(input_path).resolve(strict=True).relative_to(
            Path(e2e_root).resolve()).as_posix()
    except (OSError, ValueError) as error:
        raise BuildContractError("QEMU input path escapes the E2E root") from error
    if not isinstance(frame.parsed_json, Mapping):
        raise BuildContractError("QEMU frame is missing parsed JSON output")
    stdout = destination / "stdout.jsonl"
    output = destination / "output.json"
    atomic_write_bytes_new(stdout, frame.stdout.encode("utf-8"))
    atomic_write_new(output, _json_value(frame.parsed_json))
    return {
        "frame_id": str(frame.frame_id),
        "run_id": run_id,
        "binary_path": str(record.binary_path),
        "input_path": input_relative,
        "source_sha256": str(frame.source_sha256),
        "exit_code": frame.exit_code,
        "cause_exit_code": frame.cause_exit_code,
        "timed_out": frame.timed_out,
        "run_record_path": (Path(side) / run_id / "run-record.json").as_posix(),
        "stdout_path": (Path(side) / run_id / "stdout.jsonl").as_posix(),
        "output_artifact_path": (Path(side) / run_id / "output.json").as_posix(),
    }
