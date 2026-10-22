"""按冻结 frame manifest（帧清单）顺序逐帧执行 C++ 应用。

运行器只把 resolved config（已解析配置）中的算法参数和清单身份转换为
C++ 参数。YAML 不会传给 C++。每次调用先通过 atomic no-replace
（原子且禁止覆盖）合同创建独立 run 目录，失败帧也写入运行记录。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
from typing import Any, Mapping
import uuid

from .manifest import write_manifest
from .models import (
    FrameExecutionRecord,
    ResolvedConfig,
    RunMode,
    RunRecord,
)
from .app_registry import (
    DEFAULT_APP_ID,
    AdapterContractError,
    AdapterPreflightError,
    FrameIdentity,
    adapter_error_category,
    load_app,
    load_runtime_adapter,
)


E2E_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_ROOT = E2E_ROOT / "log/runs"
DEFAULT_TIMEOUT_SECONDS = 120.0


class RunnerContractError(ValueError):
    """带稳定 category 的配置、环境或身份失败。"""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON number is forbidden: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _load_json(path: Path) -> Mapping[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"),
                         parse_constant=_reject_constant,
                         object_pairs_hook=_unique_object)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise RunnerContractError("config", f"cannot parse frame manifest: {error}") from error
    if not isinstance(raw, dict):
        raise RunnerContractError("config", "frame manifest top level must be an object")
    return raw


def _resolve_frame_manifest(resolved: ResolvedConfig) -> tuple[Path, tuple[Mapping[str, Any], ...]]:
    configured = resolved.dataset.get("frame_manifest")
    if not isinstance(configured, str) or not configured:
        raise RunnerContractError("config", "dataset.frame_manifest is missing")
    candidate = Path(configured)
    root_env = resolved.dataset.get("root_env_var")
    configured_root_value = os.environ.get(root_env) if isinstance(root_env, str) else None
    if (resolved.dataset.get("data_availability") == "available" and
            isinstance(root_env, str) and not configured_root_value):
        raise RunnerContractError("environment", "the configured dataset data root is not configured")
    if (resolved.dataset.get("data_availability") == "available" and
            configured_root_value and not Path(configured_root_value).is_dir()):
        raise RunnerContractError("environment", "the configured dataset data root is not a directory")
    if not candidate.is_absolute():
        relative_manifest = candidate
        candidate = (Path(configured_root_value) / relative_manifest
                     if configured_root_value else E2E_ROOT / relative_manifest)
        if not configured_root_value and not candidate.is_file():
            # App-local fixture manifests may be declared relative to the descriptor's
            # fixture root. This remains generic: the shared runner uses descriptor
            # structure and does not interpret application fields or add app branches.
            fixture_root = load_app(E2E_ROOT, resolved.app_id).fixture_path(E2E_ROOT)
            fixture_candidate = fixture_root / relative_manifest
            if fixture_candidate.is_file():
                candidate = fixture_candidate
            else:
                matches = sorted(fixture_root.rglob(relative_manifest.name))
                if matches:
                    candidate = matches[0]
    candidate = candidate.resolve()
    if not candidate.is_file():
        if resolved.dataset.get("data_availability") == "unavailable":
            raise RunnerContractError(
                "environment", "the configured dataset has no real manifest or per-file hashes")
        raise RunnerContractError("environment", f"frame manifest does not exist: {candidate}")
    manifest = _load_json(candidate)
    required = {"schema_version", "dataset_id", "frame_count",
                "input_manifest_sha256", "frames"}
    if not required.issubset(manifest):
        raise RunnerContractError("config", "frame manifest is missing fields required for a run")
    if manifest["dataset_id"] != resolved.dataset.get("dataset_id"):
        raise RunnerContractError("config", "frame manifest dataset_id is inconsistent with the resolved config")
    if manifest["input_manifest_sha256"] != resolved.input_manifest_sha256:
        raise RunnerContractError("config", "frame manifest identity is inconsistent with the resolved config")
    frames = manifest["frames"]
    if not isinstance(frames, list) or isinstance(manifest["frame_count"], bool):
        raise RunnerContractError("config", "invalid frame manifest frames/frame_count type")
    if manifest["frame_count"] != len(frames) or not frames:
        raise RunnerContractError("config", "frame manifest frame_count is inconsistent or empty")
    identities: set[str] = set()
    parsed: list[Mapping[str, Any]] = []
    for index, frame in enumerate(frames):
        if not isinstance(frame, dict):
            raise RunnerContractError("config", f"frames[{index}] must be an object")
        needed = {"frame_id", "source_sha256"}
        if not needed.issubset(frame):
            raise RunnerContractError("config", f"frames[{index}] is missing identity or path")
        if frame["frame_id"] in identities:
            raise RunnerContractError("config", f"duplicate frame_id: {frame['frame_id']}")
        identities.add(frame["frame_id"])
        parsed.append(dict(frame))
    return candidate, tuple(parsed)


def resolve_binary(resolved: ResolvedConfig, binary: Path | None = None, *,
                   app_id: str = DEFAULT_APP_ID) -> Path:
    """只解析配置明确给出的本次 binary，不查找旧目录或最新产物。"""

    app = load_app(E2E_ROOT, app_id)
    frozen_app_id = os.environ.get("PCL_E2E_APP_ID")
    if frozen_app_id is not None and frozen_app_id != app.app_id:
        raise RunnerContractError("config", "PCL_E2E_APP_ID does not match the requested app_id")
    binary_env = resolved.build.get("expected_binary_env_var")
    if not isinstance(binary_env, str) or not binary_env:
        raise RunnerContractError("config", "build.expected_binary_env_var is missing")
    configured = os.environ.get(binary_env)
    if not configured:
        raise RunnerContractError("environment", f"environment variable {binary_env} is not set")
    configured_path = Path(configured).expanduser().resolve()
    requested = configured_path if binary is None else Path(binary).expanduser().resolve()
    if requested != configured_path:
        raise RunnerContractError(
            "config", f"binary argument does not match the configured path in {binary_env}")
    if not requested.is_file() or not os.access(requested, os.X_OK):
        raise RunnerContractError("environment", f"configured application binary is not executable: {requested}")
    return requested


def _number_text(value: Any, name: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RunnerContractError("config", f"{name} must be a number")
    return str(value)


def _cpp_arguments(
    resolved: ResolvedConfig, manifest_path: Path, frame: Mapping[str, Any],
    timing_mode: str,
) -> list[str]:
    adapter = load_runtime_adapter(E2E_ROOT, resolved.app_id)
    invocation_frame = dict(frame)
    invocation_frame["_timing_mode"] = timing_mode
    try:
        return list(adapter.expand_arguments(resolved, invocation_frame))
    except (AdapterContractError, AdapterPreflightError) as error:
        category = adapter_error_category(error)
        # argv expansion happens before a child process exists; preserve the
        # runner's historical execution-environment category for missing input
        # files while parser/CLI adapter failures retain preflight_error.
        if category == "preflight_error":
            category = "environment"
        raise RunnerContractError(category, str(error)) from error


def _qemu_prefix() -> tuple[str, ...]:
    explicit = os.environ.get("PCL_E2E_QEMU_COMMAND")
    if explicit:
        parsed = tuple(shlex.split(explicit))
        if not parsed:
            raise RunnerContractError("environment", "PCL_E2E_QEMU_COMMAND is empty")
        executable = Path(parsed[0])
        if not (executable.is_file() and os.access(executable, os.X_OK)) and not shutil.which(parsed[0]):
            raise RunnerContractError("environment", f"QEMU executable is unavailable: {parsed[0]}")
        return parsed
    qemu = shutil.which("qemu-riscv64")
    if qemu is None:
        raise RunnerContractError("environment", "qemu-riscv64 is not on PATH")
    sysroot = os.environ.get("PCL_E2E_QEMU_SYSROOT")
    if not sysroot:
        compiler = os.environ.get("PCL_E2E_CROSS_CC", "riscv64-unknown-linux-gnu-gcc")
        try:
            probe = subprocess.run([compiler, "-print-sysroot"], check=True,
                                   capture_output=True, text=True)
        except (OSError, subprocess.CalledProcessError) as error:
            raise RunnerContractError("environment", "cannot resolve the QEMU sysroot") from error
        sysroot = probe.stdout.strip()
    if not sysroot or not Path(sysroot).is_dir():
        raise RunnerContractError("environment", "QEMU sysroot does not exist")
    prefix = [qemu, "-L", sysroot, "-cpu", "rv64,v=true,vlen=256,elen=64"]
    target_libraries = os.environ.get("PCL_E2E_QEMU_LD_LIBRARY_PATH")
    if target_libraries:
        prefix.extend(("-E", f"LD_LIBRARY_PATH={target_libraries}"))
    return tuple(prefix)


def _parse_process_json(
    stdout: str, frame: Mapping[str, Any], resolved: ResolvedConfig,
    timing_mode: str, *, run_id: str = "runtime", side: str = "input",
) -> Mapping[str, Any]:
    lines = stdout.splitlines()
    if len(lines) != 1 or not lines[0]:
        raise ValueError("C++ stdout must contain exactly one non-empty JSONL line")
    raw = json.loads(lines[0], parse_constant=_reject_constant,
                     object_pairs_hook=_unique_object)
    if not isinstance(raw, dict):
        raise ValueError("the C++ JSONL record must be an object")
    if "timing_mode" not in raw and "frame_pair_id" not in raw:
        raise ValueError("the C++ JSONL record is missing timing_mode")
    identity = FrameIdentity(
        app_id=resolved.app_id,
        dataset_id=str(resolved.dataset["dataset_id"]),
        frame_id=str(frame["frame_id"]),
        source_sha256=str(frame["source_sha256"]),
        case=str(resolved.experiment.get("experiment_id", "correctness")),
        mode=str(resolved.experiment.get("mode") or resolved.dataset.get("adapter") or "runtime"),
        run_id=run_id,
        side=side,
    )
    adapter = load_runtime_adapter(E2E_ROOT, resolved.app_id)
    import tempfile
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jsonl") as stream:
        stream.write(stdout)
        if not stdout.endswith("\n"):
            stream.write("\n")
        stream.flush()
        try:
            adapter.parse_output(Path(stream.name), identity)
        except (AdapterContractError, AdapterPreflightError) as error:
            raise RunnerContractError(adapter_error_category(error), str(error)) from error
    return raw


def _atomic_write_new(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True,
                      indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise FileExistsError(f"refusing to overwrite run record: {path}")
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run_case(
    resolved: ResolvedConfig,
    binary: Path,
    mode: RunMode,
    *,
    frame_limit: int | None = None,
    run_root: Path | None = None,
    invocation_id: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    timing_mode: str = "correctness",
    qemu_frame_index: int = 0,
    app_id: str = DEFAULT_APP_ID,
) -> RunRecord:
    """按不可变清单顺序执行各帧，并把成功和失败记录写入独立 run 目录。"""

    if not isinstance(resolved, ResolvedConfig):
        raise TypeError("resolved must be ResolvedConfig")
    if timing_mode != "correctness":
        raise RunnerContractError(
            "invocation", "timing_mode accepts only correctness")
    if not isinstance(mode, RunMode):
        try:
            mode = RunMode(mode)
        except (TypeError, ValueError) as error:
            raise RunnerContractError("invocation", "mode accepts only local or qemu") from error
    if frame_limit is not None and (isinstance(frame_limit, bool) or
                                    not isinstance(frame_limit, int) or frame_limit < 1):
        raise RunnerContractError("invocation", "frame_limit must be a positive integer")
    if mode is RunMode.QEMU and frame_limit not in (None, 1):
        raise RunnerContractError("invocation", "QEMU allows only a single-frame smoke run")
    if (isinstance(qemu_frame_index, bool) or not isinstance(qemu_frame_index, int) or
            qemu_frame_index < 0):
        raise RunnerContractError("invocation", "qemu_frame_index must be a non-negative integer")
    if mode is not RunMode.QEMU and qemu_frame_index != 0:
        raise RunnerContractError("invocation", "qemu_frame_index is allowed only for QEMU")
    if (isinstance(timeout_seconds, bool) or
            not isinstance(timeout_seconds, (int, float)) or
            not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise RunnerContractError("invocation", "timeout_seconds must be positive")

    binary_path = resolve_binary(resolved, binary, app_id=app_id)
    frame_manifest_path, all_frames = _resolve_frame_manifest(resolved)
    if mode is RunMode.QEMU:
        if qemu_frame_index >= len(all_frames):
            raise RunnerContractError("invocation", "qemu_frame_index is past the end of the frame manifest")
        selected_frames = all_frames[qemu_frame_index:qemu_frame_index + 1]
    else:
        selected_frames = all_frames[:frame_limit] if frame_limit is not None else all_frames
    invocation = invocation_id or uuid.uuid4().hex
    qemu_prefix: tuple[str, ...] = ()
    qemu_prefix_error: Exception | None = None
    if mode is RunMode.QEMU:
        try:
            qemu_prefix = _qemu_prefix()
        except (OSError, RunnerContractError) as error:
            qemu_prefix_error = error
    directory = write_manifest(
        resolved,
        Path(run_root) if run_root is not None else DEFAULT_RUN_ROOT,
        [binary_path],
        runtime_identity={
            "app_id": app_id,
            "invocation_id": invocation,
            "mode": mode.value,
            "frame_ids": [str(frame["frame_id"]) for frame in selected_frames],
            "timeout_seconds": float(timeout_seconds),
            "timing_mode": timing_mode,
            "qemu_argv_prefix": list(qemu_prefix),
        }, app_id=app_id,
    )
    manifest_path = directory / "manifest.json"
    manifest_payload = _load_json(manifest_path)
    run_id = str(manifest_payload["run_id"])
    evidence_role = "qemu_smoke_only" if mode is RunMode.QEMU else "local_diagnostic"
    run_started = _utc_now()
    results: list[FrameExecutionRecord] = []
    if qemu_prefix_error is not None:
        failure_record = RunRecord(
            run_id=run_id, run_directory=str(directory),
            manifest_path=str(manifest_path), app_id=app_id,
            binary_path=str(binary_path), mode=mode, evidence_role=evidence_role,
            started_at_utc=run_started, finished_at_utc=_utc_now(), frames=(),
            success=False, failure_category="environment",
            failure_reason=str(qemu_prefix_error) or type(qemu_prefix_error).__name__,
        )
        _atomic_write_new(directory / "run-record.json", failure_record.to_dict())
        raise qemu_prefix_error
    try:
        for frame in selected_frames:
            arguments = _cpp_arguments(
                resolved, frame_manifest_path, frame, timing_mode)
            command = (*qemu_prefix, str(binary_path), *arguments)
            started = _utc_now()
            monotonic_start = time.monotonic()
            stdout = ""
            stderr = ""
            exit_code: int | None = None
            cause_exit_code: int | None = None
            timed_out = False
            parsed: Mapping[str, Any] | None = None
            category: str | None = None
            reason: str | None = None
            try:
                completed = subprocess.run(
                    command, capture_output=True, text=True, timeout=timeout_seconds,
                    check=False,
                )
                stdout, stderr, cause_exit_code = (
                    completed.stdout, completed.stderr, completed.returncode)
                exit_code = 0 if cause_exit_code == 0 else 5
                if cause_exit_code != 0:
                    category, reason = (
                        "execution", f"C++ process cause_exit_code={cause_exit_code}")
                else:
                    try:
                        parsed = _parse_process_json(
                            stdout, frame, resolved, timing_mode,
                            run_id=run_id, side="input")
                    except RunnerContractError as error:
                        category, reason = error.category, str(error)
                    except (json.JSONDecodeError, ValueError) as error:
                        category, reason = "parse", str(error)
            except subprocess.TimeoutExpired as error:
                exit_code = 5
                cause_exit_code = 124
                timed_out = True
                category = "timeout"
                reason = f"C++ process exceeded {timeout_seconds} seconds"
                stdout = (error.stdout.decode() if isinstance(error.stdout, bytes)
                          else (error.stdout or ""))
                stderr = (error.stderr.decode() if isinstance(error.stderr, bytes)
                          else (error.stderr or ""))
            except OSError as error:
                exit_code = 5
                cause_exit_code = error.errno or 1
                category, reason = "execution", str(error)
            finished = _utc_now()
            results.append(FrameExecutionRecord(
                dataset_id=str(resolved.dataset["dataset_id"]),
                frame_id=str(frame["frame_id"]),
                source_sha256=str(frame["source_sha256"]),
                argv=command,
                stdout=stdout,
                stderr=stderr,
                parsed_json=parsed,
                exit_code=exit_code,
                cause_exit_code=cause_exit_code,
                timed_out=timed_out,
                started_at_utc=started,
                finished_at_utc=finished,
                wall_clock_ms=(time.monotonic() - monotonic_start) * 1000.0,
                failure_category=category,
                failure_reason=reason,
            ))

    except Exception as error:
        category = (error.category if isinstance(error, RunnerContractError)
                    else "execution")
        failure_record = RunRecord(
            run_id=run_id,
            run_directory=str(directory),
            manifest_path=str(manifest_path),
            app_id=app_id,
            binary_path=str(binary_path),
            mode=mode,
            evidence_role=evidence_role,
            started_at_utc=run_started,
            finished_at_utc=_utc_now(),
            frames=tuple(results),
            success=False,
            failure_category=category,
            failure_reason=str(error) or type(error).__name__,
        )
        _atomic_write_new(directory / "run-record.json", failure_record.to_dict())
        raise
    success = all(frame.success for frame in results)
    first_failed = next((frame for frame in results if not frame.success), None)
    record = RunRecord(
        run_id=run_id,
        run_directory=str(directory),
        manifest_path=str(manifest_path),
        app_id=app_id,
        binary_path=str(binary_path),
        mode=mode,
        evidence_role=evidence_role,
        started_at_utc=run_started,
        finished_at_utc=_utc_now(),
        frames=tuple(results),
        success=success,
        failure_category=None if first_failed is None else first_failed.failure_category,
        failure_reason=None if first_failed is None else first_failed.failure_reason,
    )
    _atomic_write_new(directory / "run-record.json", record.to_dict())
    return record
