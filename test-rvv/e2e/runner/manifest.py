"""创建不可覆盖的逐次运行目录和可读的配置/调用记录。"""

from __future__ import annotations

import ctypes
import errno
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Mapping, Sequence
import uuid

import yaml

from .models import ResolvedConfig

_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _rename_noreplace(source: Path, target: Path) -> None:
    """使用 Linux renameat2(RENAME_NOREPLACE)，禁止替换已有目录。"""

    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOTSUP, "atomic no-replace publication is unavailable")
    renameat2.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if result == 0:
        return
    error_number = ctypes.get_errno()
    if error_number == errno.EEXIST:
        raise FileExistsError(errno.EEXIST, f"run directory exists; refusing overwrite: {target}")
    if error_number in (errno.ENOSYS, errno.ENOTSUP):
        raise OSError(error_number, "atomic no-replace publication is unavailable")
    raise OSError(error_number, os.strerror(error_number))


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _atomic_write_text(target: Path, content: str) -> None:
    temporary = target.with_name(f".{target.name}.tmp-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"refusing to overwrite run metadata: {target}")
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def write_manifest(
    resolved: ResolvedConfig,
    run_root: Path,
    binary_paths: Sequence[Path],
    *,
    runtime_identity: Mapping[str, Any] | None = None,
    app_id: str | None = None,
) -> Path:
    """写入本次运行的配置、调用参数和 binary 路径，不认证构建来源。"""

    runtime = _plain(runtime_identity or {})
    if not isinstance(runtime, dict):
        raise TypeError("runtime_identity must be a mapping")
    run_id = runtime.get("invocation_id") or uuid.uuid4().hex
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("invocation_id must be a safe run directory name")

    binaries = []
    for value in binary_paths:
        path = Path(value).expanduser().resolve()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise FileNotFoundError(f"application binary is unavailable: {path}")
        binaries.append(str(path))

    root = Path(run_root)
    root.mkdir(parents=True, exist_ok=True)
    target = root / run_id
    lock = root / f".{run_id}.lock"
    try:
        lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        raise FileExistsError(f"run id is already being published: {run_id}") from error
    staging: Path | None = None
    try:
        os.close(lock_fd)
        staging = Path(tempfile.mkdtemp(prefix=f".tmp-{run_id}-", dir=root))
        _atomic_write_text(
            staging / "resolved-config.yaml",
            yaml.safe_dump(resolved.to_dict(), allow_unicode=True, sort_keys=True),
        )
        manifest = {
            "schema_version": 2,
            "run_id": run_id,
            "app_id": app_id or resolved.app_id,
            "mode": runtime.get("mode"),
            "binary_paths": binaries,
            "runtime": runtime,
            "config_sha256": resolved.config_sha256,
            "input_manifest_sha256": resolved.input_manifest_sha256,
            "truth": resolved.truth.to_dict(),
            "declared_environment_variables": list(
                resolved.declared_environment_variables),
            "resolved_config_file": "resolved-config.yaml",
        }
        _atomic_write_text(
            staging / "manifest.json",
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n",
        )
        _rename_noreplace(staging, target)
        return target
    except Exception:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        if lock.exists():
            lock.unlink()
