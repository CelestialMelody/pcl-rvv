#!/usr/bin/env python3
"""准备正确性部署树，并发布抓回的运行目录。

该脚本只处理 host 侧结构化数据；它不会建立网络连接，也不会运行板卡程序。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterable, Mapping

import yaml

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

try:
    from scripts.build_support import machine_output_environment
except ModuleNotFoundError:  # Direct execution: python scripts/generate_evidence_manifest.py
    from build_support import machine_output_environment

CORRECTNESS_SIDES = ("baseline", "candidate")


def app_binary_name(e2e_root: Path | None = None, *, app_id: str) -> str:
    """从应用描述符解析二进制名，避免在多处硬编码应用名。"""

    sys_root = str(Path(__file__).resolve().parents[1])
    if sys_root not in sys.path:
        sys.path.insert(0, sys_root)
    from runner.app_registry import load_app
    root = Path(e2e_root) if e2e_root is not None else E2E_ROOT
    return load_app(root, app_id).binary_name


def without_named_argument(arguments: Iterable[str], name: str) -> list[str]:
    """Remove one option/value pair without relying on its position."""

    values = list(arguments)
    filtered: list[str] = []
    index = 0
    while index < len(values):
        if values[index] == name:
            if index + 1 >= len(values):
                raise ValueError(f"argument {name} has no value")
            index += 2
            continue
        filtered.append(values[index])
        index += 1
    return filtered


def _copy_file(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"deployment source missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as source_stream, destination.open("xb") as target_stream:
        shutil.copyfileobj(source_stream, target_stream)
    destination.chmod(source.stat().st_mode & 0o777)


def build_order_table(frames: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for frame in frames:
        for sequence_index, side in enumerate(CORRECTNESS_SIDES):
            row = {
                "dataset_id": str(frame["dataset_id"]), "case": str(frame["case"]),
                "frame_id": str(frame["frame_id"]), "pair_index": 0,
                "sequence_index": sequence_index, "side": side,
                "run_id": f"{frame['dataset_id']}-{frame['case']}-{frame['frame_id']}-{side}",
            }
            if "args_file" in frame:
                row["args_file"] = str(frame["args_file"])
            rows.append(row)
    return rows


def write_text_new(path: Path, content: str) -> None:
    """Write a generated text artifact exactly once."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    except FileExistsError as error:
        raise ValueError(f"output exists; refusing overwrite: {path}") from error


def publish_directory(*, staging: Path, output: Path) -> Path:
    """Atomically publish a populated sibling directory without replacement."""

    from runner.manifest import _rename_noreplace

    staging = Path(staging).resolve()
    output = Path(output).resolve()
    if (not staging.is_dir() or staging.is_symlink() or
            staging.parent != output.parent or output.name.startswith(".")):
        raise ValueError("staging/output must be real sibling directories")
    try:
        _rename_noreplace(staging, output)
    except FileExistsError as error:
        raise ValueError(f"output exists; refusing overwrite: {output}") from error
    return output


def prepare_deployment(
    *, e2e_root: Path, experiment: Path, profile_root: Path,
    app_root: Path, app_id: str, dependency_root: Path, compiler_prefix: str,
    output: Path, quick_runner: Path,
) -> Path:
    """从本次指定的应用 binary 和显式 PCL install 创建正确性部署树。"""

    from runner.app_registry import load_runtime_adapter
    from runner.config import resolve_experiment, select_experiment_frames
    from runner.execute import _resolve_frame_manifest
    from runner.manifest import _rename_noreplace
    from scripts.build_profile import ApplicationBuildLayout, PclBuildLayout, load_profile
    from scripts.build_support import runtime_dependency_closure

    e2e_root = Path(e2e_root).resolve()
    profile_root = Path(profile_root).resolve()
    app_root = Path(app_root).resolve()
    output_input = Path(output)
    if output_input.is_symlink() or output_input.exists():
        raise ValueError(f"deployment output exists; refusing overwrite: {output_input}")
    output = output_input.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=output.parent))
    deployment_sources: dict[str, Path | None] = {}

    def add(relative: str, source: Path) -> None:
        logical = Path(relative)
        if logical.is_absolute() or ".." in logical.parts or not relative:
            raise ValueError(f"deployment path must be relative: {relative}")
        relative_name = logical.as_posix()
        if relative_name == "deployment-files.list":
            raise ValueError("deployment-files.list is a host-side transfer input")
        resolved_source = Path(source).resolve(strict=True)
        previous = deployment_sources.get(relative_name)
        if previous is not None:
            if previous != resolved_source:
                raise ValueError(f"deployment path maps to multiple files: {relative_name}")
            return
        _copy_file(Path(source), staging / logical)
        deployment_sources[relative_name] = resolved_source

    try:
        probe = subprocess.run(
            [f"{compiler_prefix}gcc", "-print-sysroot"],
            check=True, capture_output=True, text=True)
        sysroot = Path(probe.stdout.strip()).resolve()
        if not sysroot.is_dir():
            raise ValueError("compiler sysroot is unavailable")
        readelf = f"{compiler_prefix}readelf"
        binary_name = app_binary_name(e2e_root, app_id=app_id)

        for side, profile_name in (
            ("baseline", "baseline"),
            ("candidate", "rvv"),
        ):
            profile = load_profile(e2e_root / f"config/builds/{profile_name}.yaml")
            pcl_layout = PclBuildLayout.for_profile(profile_root, profile.build_id)
            application = ApplicationBuildLayout.for_app(
                app_root, app_id, profile.build_id, binary_name)
            if not pcl_layout.install_prefix.is_dir():
                raise ValueError(f"{side} PCL install is missing: {pcl_layout.install_prefix}")
            binary = application.app_binary
            if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
                raise ValueError(f"{side} application binary is unavailable: {binary}")
            add(f"bin/{side}/{binary_name}", binary)

            closure = runtime_dependency_closure(
                binary, install_prefix=pcl_layout.install_prefix,
                dependency_root=dependency_root, sysroot=sysroot, readelf=readelf)
            roots = {
                "install": pcl_layout.install_prefix,
                "dependency": Path(dependency_root).resolve(),
                "sysroot": sysroot,
            }
            for row in closure:
                origin = row.get("origin")
                relative = Path(str(row.get("path", "")))
                names = row.get("needed_names")
                if (origin not in roots or relative.is_absolute() or
                        ".." in relative.parts or not relative.parts or
                        not isinstance(names, list) or not names):
                    raise ValueError(f"{side} runtime dependency entry is invalid")
                library = (roots[origin] / relative).resolve(strict=True)
                add(f"lib/{side}/{library.name}", library)
                for name in names:
                    if not isinstance(name, str) or Path(name).name != name:
                        raise ValueError(f"{side} runtime library name is invalid")
                    add(f"lib/{side}/{name}", library)

        resolved = resolve_experiment(
            experiment, e2e_root / "config/builds/baseline.yaml", None,
            app_id=app_id)
        add("correctness-thresholds.yaml", Path(experiment))
        frame_manifest_path, frames = _resolve_frame_manifest(resolved)
        frames = select_experiment_frames(resolved, frames)
        add("data/frame_manifest.json", frame_manifest_path)

        adapter = load_runtime_adapter(e2e_root, app_id)
        order_frames: list[dict[str, Any]] = []
        for frame in frames:
            invocation = adapter.build_board_argv(
                resolved, "baseline", {**frame, "_timing_mode": "correctness"})
            arguments = without_named_argument(invocation.argv[1:], "--timing-mode")
            for index, value in enumerate(arguments):
                candidate = Path(value)
                if not candidate.is_absolute() or not candidate.is_file():
                    continue
                try:
                    relative = candidate.resolve().relative_to(
                        frame_manifest_path.parent.resolve())
                except ValueError:
                    continue
                deployment_path = f"data/{relative.as_posix()}"
                add(deployment_path, candidate)
                arguments[index] = deployment_path

            args_relative = f"args/{frame['frame_id']}.args"
            args_path = staging / args_relative
            args_path.parent.mkdir(parents=True, exist_ok=True)
            with args_path.open("xb") as stream:
                stream.write(b"\0".join(value.encode("utf-8") for value in arguments) + b"\0")
            deployment_sources[args_relative] = None
            order_frames.append({
                "dataset_id": resolved.dataset["dataset_id"],
                "case": resolved.experiment["experiment_id"],
                "frame_id": frame["frame_id"],
                "args_file": args_relative,
            })

        header = "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
        order_path = staging / "order.tsv"
        with order_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(header)
            for row in build_order_table(order_frames):
                stream.write("\t".join(str(row.get(name, "")) for name in (
                    "dataset_id", "case", "frame_id", "pair_index",
                    "sequence_index", "side", "run_id", "args_file")) + "\n")
        deployment_sources["order.tsv"] = None
        add("run_board_quick.sh", Path(quick_runner))
        write_text_new(
            staging / "deployment-files.list",
            "".join(f"{relative}\n" for relative in sorted(deployment_sources)))
        _rename_noreplace(staging, output)
        return output
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _run_cli() -> int:
    from runner.console_output import emit_success

    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    publish = commands.add_parser("publish-directory")
    publish.add_argument("--staging", type=Path, required=True)
    publish.add_argument("--output", type=Path, required=True)
    prepare = commands.add_parser("prepare-deployment")
    prepare.add_argument("--e2e-root", type=Path, required=True)
    prepare.add_argument("--experiment", type=Path, required=True)
    prepare.add_argument("--profile-root", type=Path, required=True)
    prepare.add_argument("--app-root", type=Path, required=True)
    prepare.add_argument("--app-id", required=True)
    prepare.add_argument("--dependency-root", type=Path, required=True)
    prepare.add_argument("--compiler-prefix", required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--quick-runner", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "publish-directory":
        published = publish_directory(staging=args.staging, output=args.output)
        emit_success(
            {"status": "ok", "kind": "directory", "output": str(published)},
            human_message=f"board logs published -> {published.name}")
        return 0
    prepared = prepare_deployment(
        e2e_root=args.e2e_root, experiment=args.experiment,
        profile_root=args.profile_root, app_root=args.app_root, app_id=args.app_id,
        dependency_root=args.dependency_root, compiler_prefix=args.compiler_prefix,
        output=args.output, quick_runner=args.quick_runner)
    file_count = len((prepared / "deployment-files.list").read_text(
        encoding="utf-8").splitlines())
    emit_success(
        {"status": "ok", "kind": "deployment", "file_count": file_count},
        human_message=f"deployment tree prepared ({file_count} files)")
    return 0


def _main() -> int:
    try:
        return _run_cli()
    except subprocess.CalledProcessError as error:
        from runner.exit_status import EXIT_STATUSES, machine_error

        payload = machine_error(
            "external_command_failure", "external command failed",
            cause_exit_code=error.returncode)
        from runner.console_output import emit_error
        emit_error(payload)
        return EXIT_STATUSES["external_command_failure"]
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        from runner.exit_status import EXIT_STATUSES, machine_error

        payload = machine_error("contract_error", str(error))
        from runner.console_output import emit_error
        emit_error(payload)
        return EXIT_STATUSES["contract_error"]


if __name__ == "__main__":
    raise SystemExit(_main())
