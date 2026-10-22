#!/usr/bin/env python3
"""解析 baseline/RVV 构建配置，并编排当前 binary 的 QEMU correctness。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from typing import Any, Iterable, Mapping, Sequence

from jsonschema import Draft202012Validator
import yaml

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from runner.app_registry import load_app, load_runtime_adapter
from runner.config import resolve_experiment
from runner.consumer import parse_frame_execution
from runner.execute import run_case, _resolve_frame_manifest
from runner.models import RunMode
from scripts.build_support import (
    BuildContractError,
    ExternalCommandError,
    add_qemu_dataset_root_environment,
    atomic_write_new,
    machine_output_environment,
    qemu_primary_input_path,
    run,
)
from scripts.pcl_module_set import PclModuleSet, load_module_set
from scripts.qemu_evidence import prepare_artifact_root, publish_frame_evidence

ISA_FLAG = "-march=rv64gcv_zvl256b"
ABI_FLAG = "-mabi=lp64d"
RVV_DEFINE = "-D__RVV10__"
QEMU_CPU = "rv64,v=true,vlen=256,elen=64"
PROFILE_MATRIX = {
    "baseline": ("main_baseline", False, True, True),
    "rvv": ("main_candidate", True, True, True),
}
PCL_LINK_LIBRARY_ORDER = (
    "registration", "segmentation", "filters", "sample_consensus", "search",
    "features", "ml", "kdtree", "octree", "common",
)


@dataclass(frozen=True)
class Profile:
    path: Path
    raw: Mapping[str, Any]
    build_id: str
    profile_role: str
    pcl_explicit_rvv: bool
    eigen_rvv: bool
    compiler_auto_vectorization: bool
    isa: str
    abi: str
    install_env_var: str
    binary_env_var: str
    module_set: PclModuleSet


def load_profile(path: Path) -> Profile:
    path = Path(path).resolve()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        schema = yaml.safe_load(
            (E2E_ROOT / "config/schema/build.schema.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise BuildContractError(f"cannot read build profile/schema: {error}") from error
    if not isinstance(raw, dict):
        raise BuildContractError(f"build profile top level must be a mapping: {path}")
    errors = sorted(Draft202012Validator(schema).iter_errors(raw),
                    key=lambda error: list(error.absolute_path))
    if errors:
        details = "; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
            for error in errors)
        raise BuildContractError(f"build profile schema validation failed: {details}")
    build_id = raw["build_id"]
    if not isinstance(build_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", build_id):
        raise BuildContractError("build_id must be a safe path component")
    values = (raw["pcl_explicit_rvv"], raw["eigen_rvv"],
              raw["compiler_auto_vectorization"])
    if any(not isinstance(value, bool) for value in values):
        raise BuildContractError("profile vectorization settings must be booleans")
    module_set_id = str(raw["pcl_module_set"])
    module_path = E2E_ROOT / f"config/pcl-module-sets/{module_set_id}.yaml"
    module_set = load_module_set(module_path)
    return Profile(
        path=path, raw=raw, build_id=build_id, profile_role=str(raw["profile_role"]),
        pcl_explicit_rvv=values[0], eigen_rvv=values[1],
        compiler_auto_vectorization=values[2], isa=str(raw["isa"]), abi=str(raw["abi"]),
        install_env_var=str(raw["pcl_install_prefix_env_var"]),
        binary_env_var=str(raw["expected_binary_env_var"]), module_set=module_set,
    )


def validate_profile_matrix(profiles: Iterable[Profile]) -> None:
    indexed: dict[str, Profile] = {}
    for profile in profiles:
        if profile.build_id in indexed:
            raise BuildContractError(f"duplicate build_id: {profile.build_id}")
        indexed[profile.build_id] = profile
    if set(indexed) != set(PROFILE_MATRIX):
        raise BuildContractError("build profiles must contain exactly baseline and rvv")
    for build_id, expected in PROFILE_MATRIX.items():
        profile = indexed[build_id]
        actual = (profile.profile_role, profile.pcl_explicit_rvv,
                  profile.eigen_rvv, profile.compiler_auto_vectorization)
        if actual != expected or profile.isa != "rv64gcv_zvl256b" or profile.abi != "lp64d":
            raise BuildContractError(f"{build_id} profile settings do not match the E2E contract")
    compare_main_profiles(indexed["baseline"], indexed["rvv"])


def compare_main_profiles(baseline: Profile, candidate: Profile) -> None:
    if baseline.profile_role != "main_baseline" or candidate.profile_role != "main_candidate":
        raise BuildContractError("baseline/rvv profile roles are invalid")
    if (baseline.eigen_rvv != candidate.eigen_rvv or
            baseline.compiler_auto_vectorization != candidate.compiler_auto_vectorization or
            baseline.isa != candidate.isa or baseline.abi != candidate.abi or
            baseline.pcl_explicit_rvv or not candidate.pcl_explicit_rvv):
        raise BuildContractError("baseline and rvv profiles differ beyond the explicit PCL RVV define")
    ignored = {"build_id", "profile_role", "pcl_explicit_rvv",
               "pcl_install_prefix_env_var", "expected_binary_env_var"}
    if ({key: value for key, value in baseline.raw.items() if key not in ignored} !=
            {key: value for key, value in candidate.raw.items() if key not in ignored}):
        raise BuildContractError("baseline and rvv build settings are not otherwise equivalent")


@dataclass(frozen=True)
class PclBuildLayout:
    profile_root: Path
    pcl_build_dir: Path
    install_prefix: Path

    @classmethod
    def for_profile(cls, output_root: Path, build_id: str) -> "PclBuildLayout":
        output_root = Path(output_root).expanduser().resolve()
        root = output_root / build_id
        if output_root not in root.parents:
            raise BuildContractError("PCL profile path escapes PROFILE_BUILD_ROOT")
        return cls(root, root / "pcl-build", root / "install")


@dataclass(frozen=True)
class ApplicationBuildLayout:
    application_root: Path
    objects_dir: Path
    app_binary: Path
    build_id: str

    @classmethod
    def for_app(cls, output_root: Path, app_id: str, build_id: str,
                binary_name: str) -> "ApplicationBuildLayout":
        output_root = Path(output_root).expanduser().resolve()
        root = output_root / app_id / build_id
        if output_root not in root.parents:
            raise BuildContractError("application path escapes APP_BUILD_ROOT")
        return cls(root, root / "objects", root / "app" / binary_name, build_id)


def app_compile_flags(profile: Profile) -> tuple[str, ...]:
    flags = ["-std=c++17", "-O3", "-g", ISA_FLAG, ABI_FLAG, "-fPIC",
             "-DPCL_NO_PRECOMPILE", "-DPCL_SILENCE_MALLOC_WARNING=1"]
    if not profile.compiler_auto_vectorization:
        flags.append("-fno-tree-vectorize")
    if profile.eigen_rvv:
        flags.extend(("-mrvv-vector-bits=zvl", "-DEIGEN_RISCV64_USE_RVV10",
                      "-DEIGEN_RISCV64_DEFAULT_LMUL=2"))
    if profile.pcl_explicit_rvv:
        flags.append(RVV_DEFINE)
    return tuple(flags)


def normalized_cmake_args(
    profile: Profile, layout: PclBuildLayout, *, source_root: Path,
    dependency_root: Path, compiler_prefix: str,
) -> tuple[str, ...]:
    source_root = Path(source_root).resolve()
    dependency_root = Path(dependency_root).resolve()
    c_flags = [ISA_FLAG, ABI_FLAG, "-O3", "-fPIC"]
    cxx_flags = list(c_flags)
    if not profile.compiler_auto_vectorization:
        c_flags.append("-fno-tree-vectorize")
        cxx_flags.append("-fno-tree-vectorize")
    if profile.eigen_rvv:
        cxx_flags.extend(("-mrvv-vector-bits=zvl", "-DEIGEN_RISCV64_USE_RVV10",
                          "-DEIGEN_RISCV64_DEFAULT_LMUL=2"))
    if profile.pcl_explicit_rvv:
        c_flags.append(RVV_DEFINE)
        cxx_flags.append(RVV_DEFINE)
    dependency_includes = [
        dependency_root / "boost/include",
        dependency_root / "eigen-rvv/include/eigen3",
        dependency_root / "flann/include",
        dependency_root / "lz4/include",
        dependency_root / "hdf5/include",
        dependency_root / "libpng/include",
        dependency_root / "zlib/include",
    ]
    c_flags.extend(f"-I{path}" for path in dependency_includes)
    cxx_flags.extend(f"-I{path}" for path in dependency_includes)
    prefixes = [dependency_root / name for name in
                ("boost", "eigen-rvv", "flann", "lz4", "hdf5", "libpng", "zlib")]
    return (
        "-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=riscv64",
        f"-DCMAKE_C_COMPILER={compiler_prefix}gcc",
        f"-DCMAKE_CXX_COMPILER={compiler_prefix}g++",
        f"-DCMAKE_INSTALL_PREFIX={layout.install_prefix}",
        "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        "-DCMAKE_BUILD_RPATH_USE_ORIGIN=ON", "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
        "-DCMAKE_BUILD_RPATH=$ORIGIN", "-DCMAKE_INSTALL_RPATH=$ORIGIN",
        "-DBUILD_SHARED_LIBS=ON", "-DBUILD_TESTS=OFF", "-DBUILD_global_tests=OFF",
        "-DBUILD_apps=OFF", "-DBUILD_examples=OFF", "-DBUILD_benchmarks=OFF",
        "-DBUILD_tools=OFF", "-DPCL_ONLY_CORE_POINT_TYPES=ON",
        *profile.module_set.cmake_args(), "-DWITH_CUDA=OFF", "-DWITH_VTK=OFF",
        "-DWITH_OPENGL=OFF", "-DWITH_LIBUSB=OFF", "-DWITH_OPENNI=OFF",
        "-DWITH_OPENNI2=OFF", "-DWITH_PCAP=OFF", "-DWITH_QHULL=OFF",
        "-DWITH_SYSTEM_CJSON=ON", "-DBoost_NO_SYSTEM_PATHS=ON",
        f"-DBOOST_ROOT={dependency_root / 'boost'}",
        f"-DBOOST_INCLUDEDIR={dependency_root / 'boost/include'}",
        f"-DBOOST_LIBRARYDIR={dependency_root / 'boost/lib'}",
        f"-DEigen3_DIR={dependency_root / 'eigen-rvv/share/eigen3/cmake'}",
        f"-DCMAKE_PREFIX_PATH={';'.join(str(item) for item in prefixes)}",
        f"-DCMAKE_FIND_ROOT_PATH={';'.join(str(item) for item in prefixes)}",
        "-DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER",
        "-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH",
        "-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH",
        "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH",
        f"-DCMAKE_C_FLAGS={' '.join(c_flags)}",
        f"-DCMAKE_CXX_FLAGS={' '.join(cxx_flags)}",
    )


def app_link_libraries(profile: Profile | None = None,
                       required_modules: Sequence[str] | None = None) -> tuple[str, ...]:
    selected = set(PCL_LINK_LIBRARY_ORDER if profile is None else profile.module_set.modules)
    if required_modules is not None:
        required = set(required_modules)
        if not required.issubset(selected):
            raise BuildContractError("application PCL modules exceed the shared module set")
        selected = required
    return (
        *(f"-lpcl_{module}" for module in PCL_LINK_LIBRARY_ORDER if module in selected),
        "-lflann_cpp", "-llz4", "-lboost_filesystem", "-lboost_iostreams",
        "-lboost_json", "-lboost_system", "-lz", "-lpthread", "-lm",
    )


def qemu_frame_indices(
    resolved: Any, frames: Sequence[Mapping[str, Any]],
) -> tuple[int, ...]:
    evidence = resolved.experiment.get("evidence", {})
    cases = evidence.get("qemu_cases") if isinstance(evidence, Mapping) else None
    if cases is None:
        return tuple(range(min(5, len(frames))))
    if (not isinstance(cases, (list, tuple)) or not cases or
            not all(isinstance(case, str) and case for case in cases)):
        raise BuildContractError("experiment.evidence.qemu_cases must be a non-empty string list")
    wanted = set(cases)
    mode = resolved.experiment.get("mode")
    selected: list[int] = []
    found: set[str] = set()
    for index, frame in enumerate(frames):
        tags = frame.get("case_tags") if isinstance(frame, Mapping) else None
        if (isinstance(mode, str) and
                any(isinstance(item, Mapping) and "mode" in item for item in frames) and
                isinstance(frame, Mapping) and frame.get("mode") != mode):
            continue
        if isinstance(tags, (list, tuple)) and len(tags) == 1 and tags[0] in wanted:
            selected.append(index)
            found.add(str(tags[0]))
    if found != wanted:
        raise BuildContractError(
            "experiment.evidence.qemu_cases do not match frame manifest cases: "
            f"missing={sorted(wanted - found)}")
    return tuple(selected)


def _qemu_command_prefix(
    *, qemu: str, profile: Profile, layout: PclBuildLayout,
    dependency_root: Path, compiler_prefix: str,
) -> tuple[str, ...]:
    executable = shutil.which(qemu) or (str(Path(qemu).resolve()) if Path(qemu).is_file() else None)
    if not executable or not os.access(executable, os.X_OK):
        raise BuildContractError(f"QEMU executable is unavailable: {qemu}")
    sysroot_text = run((f"{compiler_prefix}gcc", "-print-sysroot"),
                       env=machine_output_environment()).stdout.strip()
    sysroot = Path(sysroot_text).resolve() if sysroot_text else Path()
    if not sysroot_text or not sysroot.is_dir():
        raise BuildContractError("compiler sysroot is unavailable for QEMU")
    library_paths = (
        layout.install_prefix / "lib", dependency_root / "boost/lib",
        dependency_root / "flann/lib", dependency_root / "lz4/lib",
        dependency_root / "hdf5/lib", dependency_root / "zlib/lib",
        dependency_root / "libpng/lib",
    )
    missing = [str(path) for path in library_paths if not path.is_dir()]
    if missing:
        raise BuildContractError("QEMU library path is missing: " + ", ".join(missing))
    library_path = ":".join(str(path.resolve()) for path in library_paths)
    return (executable, "-L", str(sysroot), "-cpu", QEMU_CPU,
            "-E", f"LD_LIBRARY_PATH={library_path}")


@contextmanager
def _environment_overlay(values: Mapping[str, str]):
    previous: dict[str, str | None] = {}
    try:
        for name, value in values.items():
            previous[name] = os.environ.get(name)
            os.environ[name] = value
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def qemu_smoke(*, experiment: Path, output_root: Path, app_root: Path,
               app_id: str, dependency_root: Path, compiler_prefix: str,
               qemu: str, summary_path: Path) -> Path:
    from runner.config import resolve_experiment

    app = load_app(E2E_ROOT, app_id)
    artifact_relative, artifact_root = prepare_artifact_root(Path(summary_path))
    profiles = {side: load_profile(E2E_ROOT / f"config/builds/{name}.yaml")
                for side, name in (("baseline", "baseline"), ("candidate", "rvv"))}
    pcl_layouts = {side: PclBuildLayout.for_profile(output_root, profile.build_id)
                   for side, profile in profiles.items()}
    app_layouts = {side: ApplicationBuildLayout.for_app(
        app_root, app_id, profile.build_id, app.binary_name)
        for side, profile in profiles.items()}
    dependency_root = Path(dependency_root).resolve()
    frame_records: dict[str, dict[str, Any]] = {}
    side_payload: dict[str, Any] = {}
    for side in ("baseline", "candidate"):
        profile, pcl, application = (
            profiles[side], pcl_layouts[side], app_layouts[side])
        if not application.app_binary.is_file() or not os.access(application.app_binary, os.X_OK):
            raise BuildContractError(
                f"QEMU requires the binary built by this invocation: {application.app_binary}")
        if not pcl.install_prefix.is_dir():
            raise BuildContractError(f"configured PCL install is missing: {pcl.install_prefix}")
        resolved = resolve_experiment(experiment, profile.path, None, app_id=app_id)
        prefix = _qemu_command_prefix(
            qemu=qemu, profile=profile, layout=pcl,
            dependency_root=dependency_root, compiler_prefix=compiler_prefix)
        environment = {
            "PCL_E2E_APP_ID": app_id,
            profile.binary_env_var: str(application.app_binary.resolve()),
            profile.install_env_var: str(pcl.install_prefix.resolve()),
            "PCL_E2E_QEMU_COMMAND": shlex.join(prefix),
            "PCL_E2E_QEMU_LD_LIBRARY_PATH": prefix[-1].split("=", 1)[1],
            "PCL_E2E_QEMU_SYSROOT": prefix[2],
            "PCL_E2E_CROSS_CC": f"{compiler_prefix}gcc",
        }
        if app_id == "lidar_ground_cluster":
            environment["PCL_E2E_DATA_ROOT"] = str(E2E_ROOT)
        add_qemu_dataset_root_environment(environment, resolved, app, E2E_ROOT)
        with _environment_overlay(environment):
            _, frames = _resolve_frame_manifest(resolved)
            indices = qemu_frame_indices(resolved, frames)
            records = [run_case(
                resolved, application.app_binary, RunMode.QEMU, frame_limit=1,
                qemu_frame_index=index, timing_mode="correctness",
                invocation_id=f"qemu-{uuid.uuid4().hex}",
                run_root=artifact_root / side, app_id=app_id,
            ) for index in indices]
        if not records or any(not record.success for record in records):
            failed = [record.failure_reason for record in records if not record.success]
            raise BuildContractError(
                f"QEMU {side} correctness execution failed: {'; '.join(str(item) for item in failed)}")
        adapter = load_runtime_adapter(E2E_ROOT, app_id)
        parsed_rows: dict[str, Any] = {}
        evidence_rows = []
        for record in records:
            frame = record.frames[0]
            parsed = parse_frame_execution(
                frame, resolved=resolved, adapter=adapter, app_id=app_id,
                run_id=record.run_id, side=side)
            parsed_rows[frame.frame_id] = parsed
            input_path = qemu_primary_input_path(frame.argv)
            evidence_rows.append(publish_frame_evidence(
                artifact_root=artifact_root, side=side, record=record, frame=frame,
                input_path=input_path, e2e_root=E2E_ROOT))
        frame_records[side] = parsed_rows
        side_payload[side] = {
            "binary_path": str(application.app_binary),
            "install_prefix": str(pcl.install_prefix),
            "frames": evidence_rows,
        }

    if set(frame_records["baseline"]) != set(frame_records["candidate"]):
        raise BuildContractError("QEMU baseline/candidate frame sets differ")
    resolved = resolve_experiment(
        experiment, profiles["baseline"].path, None, app_id=app_id)
    adapter = load_runtime_adapter(E2E_ROOT, app_id)
    correctness = []
    for frame_id in frame_records["baseline"]:
        report = adapter.compare_correctness(
            frame_records["baseline"][frame_id], frame_records["candidate"][frame_id],
            resolved.experiment["correctness"])
        correctness.append({
            "frame_id": frame_id, "correctness_pass": report.correctness_pass,
            "comparison": report.to_dict(),
        })
    if not correctness or not all(row["correctness_pass"] for row in correctness):
        raise BuildContractError("QEMU baseline/candidate correctness comparison failed")
    summary = {
        "schema_version": 8, "app_id": app_id,
        "evidence_role": "qemu_correctness",
        "performance_conclusion_allowed": False, "decision_bucket": None,
        "artifact_root": artifact_relative, "sides": side_payload,
        "correctness": correctness,
    }
    atomic_write_new(Path(summary_path), summary)
    return Path(summary_path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate profiles or run paired QEMU correctness")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--config-dir", type=Path, default=E2E_ROOT / "config/builds")
    # The caller prints its own status line when this is a prerequisite of a build;
    # repeating "profiles are valid" for every app buries the build results.
    validate.add_argument("--quiet", action="store_true")
    smoke = commands.add_parser("qemu-smoke")
    smoke.add_argument("--experiment", type=Path, required=True)
    smoke.add_argument("--output-root", type=Path, required=True)
    smoke.add_argument("--app-root", type=Path, required=True)
    smoke.add_argument("--app-id", required=True)
    smoke.add_argument("--dependency-root", type=Path, required=True)
    smoke.add_argument("--compiler-prefix", required=True)
    smoke.add_argument("--qemu", required=True)
    smoke.add_argument("--summary", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.command == "validate":
            profiles = [load_profile(path) for path in sorted(args.config_dir.glob("*.yaml"))]
            validate_profile_matrix(profiles)
            payload = {"status": "ok", "profiles": len(profiles)}
            message = "baseline and rvv build profiles are valid"
            if args.quiet:
                return 0
        else:
            path = qemu_smoke(
                experiment=args.experiment, output_root=args.output_root,
                app_root=args.app_root, app_id=args.app_id,
                dependency_root=args.dependency_root,
                compiler_prefix=args.compiler_prefix, qemu=args.qemu,
                summary_path=args.summary)
            payload = {"status": "ok", "summary": str(path)}
            message = f"paired QEMU correctness passed -> {path.name}"
        from runner.console_output import emit_success
        emit_success(payload, human_message=message)
        return 0
    except ExternalCommandError as error:
        from runner.exit_status import EXIT_STATUSES, machine_error
        payload = machine_error("external_command_failure", str(error),
                                cause_exit_code=error.cause_exit_code)
        from runner.console_output import emit_error
        emit_error(payload)
        return EXIT_STATUSES["external_command_failure"]
    except (BuildContractError, OSError, ValueError, KeyError) as error:
        from runner.exit_status import EXIT_STATUSES, machine_error
        payload = machine_error("contract_error", str(error))
        from runner.console_output import emit_error
        emit_error(payload)
        return EXIT_STATUSES["contract_error"]


if __name__ == "__main__":
    raise SystemExit(main())
