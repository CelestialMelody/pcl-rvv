"""共享构建命令、QEMU 输入解析与动态依赖定位。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import subprocess
import threading
from typing import Any, Mapping, Sequence
import uuid


CONFIG_HINT = "test-rvv/e2e/config.mk.example"


class BuildContractError(ValueError):
    """构建配置、路径或应用运行合同无效。"""


class BuildPrerequisiteError(ValueError):
    """显式安装实体或本机工具不可用。"""


class ExternalCommandError(BuildContractError):
    """外部命令失败，并保留原始退出码。"""

    def __init__(self, message: str, *, cause_exit_code: int) -> None:
        super().__init__(message)
        self.cause_exit_code = cause_exit_code


def qemu_primary_input_path(argv: Sequence[str]) -> Path:
    """解析应用 argv 中的主 PCD 输入路径。"""

    for option in ("--source-pcd", "--pcd"):
        try:
            value = argv[argv.index(option) + 1]
        except ValueError:
            continue
        except IndexError as error:
            raise BuildContractError(f"QEMU input option {option} has no value") from error
        path = Path(value)
        if not path.is_absolute() or not path.is_file():
            raise BuildContractError(f"QEMU input {option} must name an existing absolute file")
        return path.resolve()
    raise BuildContractError("QEMU argv is missing --source-pcd or --pcd")


def add_qemu_dataset_root_environment(
    environment: dict[str, str], resolved: Any, app: Any, e2e_root: Path,
) -> None:
    """在调用方未设置时，从应用 fixture 定位 dataset root。"""

    root_env = resolved.dataset.get("root_env_var")
    if not isinstance(root_env, str) or not root_env or root_env in environment:
        return
    fixture_root = app.fixture_path(e2e_root).resolve()
    manifest_value = resolved.dataset.get("frame_manifest")
    dataset_root = fixture_root
    if isinstance(manifest_value, str) and manifest_value:
        manifest = Path(manifest_value)
        if not manifest.is_absolute():
            manifest = fixture_root / manifest
        if not manifest.is_file():
            matches = sorted(fixture_root.rglob(manifest.name))
            if matches:
                dataset_root = matches[0].parent
    environment[root_env] = str(dataset_root)


def atomic_write_new(path: Path, payload: object) -> None:
    """创建新的 JSON 文件，不覆盖既有路径。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    indent=2, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError as error:
            raise BuildContractError(f"refusing to overwrite existing artifact: {path}") from error
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_bytes_new(path: Path, payload: bytes) -> None:
    """创建新的原始字节文件，不覆盖既有路径。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError as error:
            raise BuildContractError(f"refusing to overwrite existing artifact: {path}") from error
    finally:
        temporary.unlink(missing_ok=True)


def run(command: Sequence[str], *, log: Path | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | str | None = None,
        progress_label: str | None = None,
        progress_activity: str = "Working",
        progress_phase: str = "step",
        progress=None) -> subprocess.CompletedProcess[str]:
    """Run one command, optionally behind a progress display.

    ``progress`` lets a caller share one display across several commands (a
    compiler loop), so the log gets one line for the whole loop instead of one line
    per translation unit. The caller then owns ``finish()``.
    """

    reader_errors: list[BaseException] = []
    owns_display = progress is None
    if progress_label is None and progress is None:
        completed = subprocess.run(
            command, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, env=env, cwd=cwd, check=False)
    else:
        if progress is not None:
            display = progress
        else:
            from runner.console_output import ProgressDisplay

            display = ProgressDisplay(progress_label, activity=progress_activity,
                                      phase=progress_phase)
        process = subprocess.Popen(
            command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=env, cwd=cwd)
        assert process.stdout is not None
        lines: list[str] = []
        pending: queue.Queue[str | None] = queue.Queue()

        def read_output() -> None:
            try:
                for line in process.stdout:
                    pending.put(line)
            except BaseException as error:
                reader_errors.append(error)
            finally:
                pending.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        finished_reading = False
        while not finished_reading:
            try:
                line = pending.get(timeout=0.1)
            except queue.Empty:
                display.render()
                continue
            if line is None:
                finished_reading = True
            else:
                lines.append(line)
                display.observe(line)
        if reader_errors and process.poll() is None:
            process.terminate()
        try:
            return_code = process.wait(timeout=2 if reader_errors else None)
        except subprocess.TimeoutExpired:
            process.kill()
            return_code = process.wait()
        reader.join()
        if owns_display:
            display.finish(success=return_code == 0 and not reader_errors)
        completed = subprocess.CompletedProcess(
            command, return_code, stdout="".join(lines), stderr=None)
    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(completed.stdout, encoding="utf-8")
    if reader_errors:
        raise BuildContractError(
            f"cannot read progress output for: {shlex.join(command)}") from reader_errors[0]
    if completed.returncode:
        raise ExternalCommandError(
            f"command failed (exit={completed.returncode}): {shlex.join(command)}"
            + (f"; diagnostics in {log}" if log is not None else ""),
            cause_exit_code=completed.returncode,
        )
    return completed


def machine_output_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.update({"LC_ALL": "C", "LANG": "C", "LANGUAGE": ""})
    return environment


def _readelf_command(readelf: str | None = None) -> str:
    if readelf:
        if shutil.which(readelf):
            return readelf
        raise BuildPrerequisiteError(f"configured readelf is unavailable: {readelf}")
    command = shutil.which("readelf") or shutil.which("llvm-readelf")
    if command is None:
        raise BuildPrerequisiteError(
            f"missing readelf; see {CONFIG_HINT} to configure the toolchain")
    return command


def dynamic_needed(path: Path, *, readelf: str | None = None) -> list[str]:
    completed = run((_readelf_command(readelf), "-d", str(path)),
                    env=machine_output_environment())
    return sorted(set(re.findall(r"Shared library: \[([^]]+)\]", completed.stdout)))


def elf_interpreter(path: Path, *, readelf: str | None = None) -> str:
    completed = run((_readelf_command(readelf), "-l", str(path)),
                    env=machine_output_environment())
    match = re.search(r"Requesting program interpreter:\s*([^]\s]+)", completed.stdout)
    if match is None:
        raise BuildContractError(f"ELF missing program interpreter: {path}")
    return match.group(1)


def runtime_dependency_closure(
    binary: Path, *, install_prefix: Path, dependency_root: Path,
    sysroot: Path, readelf: str | None = None,
) -> list[dict[str, Any]]:
    """从 ELF 的真实 NEEDED 项递归解析部署所需库及 loader 别名。"""

    binary = Path(binary).resolve(strict=True)
    install = Path(install_prefix).resolve(strict=True)
    dependencies = Path(dependency_root).resolve(strict=True)
    system = Path(sysroot).resolve(strict=True)
    roots = [
        ("install", install, install / "lib"),
        ("dependency", dependencies, dependencies / "boost/lib"),
        ("dependency", dependencies, dependencies / "flann/lib"),
        ("dependency", dependencies, dependencies / "lz4/lib"),
        ("dependency", dependencies, dependencies / "hdf5/lib"),
        ("dependency", dependencies, dependencies / "zlib/lib"),
        ("dependency", dependencies, dependencies / "libpng/lib"),
        ("sysroot", system, system / "lib"),
        ("sysroot", system, system / "lib64/lp64d"),
        ("sysroot", system, system / "usr/lib"),
        ("sysroot", system, system / "usr/lib64/lp64d"),
    ]
    interpreter = Path(elf_interpreter(binary, readelf=readelf))
    if not interpreter.is_absolute() or not interpreter.name:
        raise BuildContractError(f"ELF interpreter path is invalid: {interpreter}")

    pending = [*dynamic_needed(binary, readelf=readelf), interpreter.name]
    resolved: dict[tuple[str, str], set[str]] = {}
    seen: set[str] = set()
    while pending:
        soname = pending.pop()
        if soname in seen:
            continue
        seen.add(soname)
        matches: dict[tuple[str, str], tuple[str, Path]] = {}
        for origin, root, search in roots:
            candidate = search / soname
            if not candidate.exists():
                continue
            actual = candidate.resolve(strict=True)
            if not actual.is_file() or root not in actual.parents:
                continue
            relative = actual.relative_to(root).as_posix()
            matches[(origin, relative)] = (origin, actual)
        if len(matches) != 1:
            if not matches:
                raise BuildPrerequisiteError(f"cannot resolve runtime library: {soname}")
            raise BuildContractError(f"runtime library resolution is ambiguous: {soname}")
        (origin, relative), (_same_origin, actual) = next(iter(matches.items()))
        names = resolved.setdefault((origin, relative), set())
        names.add(soname)
        pending.extend(dynamic_needed(actual, readelf=readelf))
    return [
        {"origin": origin, "path": relative, "needed_names": sorted(names)}
        for (origin, relative), names in sorted(resolved.items())
    ]
