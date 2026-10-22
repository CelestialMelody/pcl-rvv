#!/usr/bin/env python3
"""显式构建 PCL profile，或在既有 PCL install 上构建一个应用 binary。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Sequence

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from runner.app_registry import load_app
from scripts.build_profile import (
    ApplicationBuildLayout,
    PclBuildLayout,
    PCL_LINK_LIBRARY_ORDER,
    Profile,
    app_compile_flags,
    app_link_libraries,
    load_profile,
    normalized_cmake_args,
)
from scripts.build_support import (
    BuildContractError,
    BuildPrerequisiteError,
    ExternalCommandError,
    machine_output_environment,
    run,
    runtime_dependency_closure,
)


def _require_command(name: str) -> None:
    if not shutil.which(name):
        raise BuildPrerequisiteError(f"required build tool is unavailable: {name}")


def _require_file(path: Path, description: str) -> None:
    if not Path(path).is_file():
        raise BuildPrerequisiteError(f"required {description} is missing: {path}")


def _require_library(directory: Path, library: str) -> None:
    prefix = directory / f"lib{library}.so"
    if prefix.is_file() or any(directory.glob(f"lib{library}.so.*")):
        return
    archive = directory / f"lib{library}.a"
    if archive.is_file():
        return
    raise BuildPrerequisiteError(f"required library lib{library} is missing under {directory}")


def _required_pcl_libraries(profile: Profile, app) -> tuple[str, ...]:
    selected = set(profile.module_set.modules) & set(app.required_pcl_modules)
    return tuple(module for module in PCL_LINK_LIBRARY_ORDER if module in selected)


def _check_application_inputs(
    profile: Profile, app, install_prefix: Path, dependency_root: Path,
    compiler_prefix: str,
) -> Path:
    for command in (f"{compiler_prefix}gcc", f"{compiler_prefix}g++",
                    f"{compiler_prefix}readelf"):
        _require_command(command)
    if not install_prefix.is_dir() or install_prefix.is_symlink():
        raise BuildPrerequisiteError(
            f"PCL install prefix is unavailable: {install_prefix}; "
            "build the PCL profile first with build-pcl "
            "(doc/runbook.zh.md, 从源码构建 PCL profiles) and pass PROFILE_BUILD_ROOT")
    if not dependency_root.is_dir():
        raise BuildPrerequisiteError(f"dependency root is unavailable: {dependency_root}")
    include_root = install_prefix / "include/pcl-1.15"
    for header in ("pcl/pcl_config.h", "pcl/point_cloud.h", "pcl/point_types.h"):
        _require_file(include_root / header, "PCL header")
    for module in _required_pcl_libraries(profile, app):
        _require_library(install_prefix / "lib", f"pcl_{module}")

    dependency_headers = (
        dependency_root / "eigen-rvv/include/eigen3/Eigen/Core",
        dependency_root / "boost/include/boost/version.hpp",
        dependency_root / "flann/include/flann/flann.hpp",
        dependency_root / "lz4/include/lz4.h",
    )
    for header in dependency_headers:
        _require_file(header, "dependency header")
    for directory, names in (
        (dependency_root / "boost/lib",
         ("boost_filesystem", "boost_iostreams", "boost_json", "boost_system")),
        (dependency_root / "flann/lib", ("flann_cpp",)),
        (dependency_root / "lz4/lib", ("lz4",)),
        (dependency_root / "zlib/lib", ("z",)),
    ):
        for name in names:
            _require_library(directory, name)
    for source in app.source_paths(E2E_ROOT):
        _require_file(source, "application source")
    for include in app.include_paths(E2E_ROOT):
        if not include.is_dir():
            raise BuildPrerequisiteError(f"application include directory is missing: {include}")
    sysroot_text = run((f"{compiler_prefix}gcc", "-print-sysroot"),
                       env=machine_output_environment()).stdout.strip()
    if not sysroot_text or not Path(sysroot_text).is_dir():
        raise BuildPrerequisiteError(f"compiler sysroot is unavailable: {sysroot_text}")
    return Path(sysroot_text).resolve()


def _application_commands(
    profile: Profile, pcl: PclBuildLayout, layout: ApplicationBuildLayout,
    dependency_root: Path, compiler_prefix: str, app_id: str,
) -> tuple[list[list[str]], list[Path]]:
    app = load_app(E2E_ROOT, app_id)
    compiler = f"{compiler_prefix}g++"
    includes = [
        *app.include_paths(E2E_ROOT),
        pcl.install_prefix / "include/pcl-1.15",
        dependency_root / "eigen-rvv/include/eigen3",
        dependency_root / "boost/include",
        dependency_root / "flann/include",
        dependency_root / "lz4/include",
    ]
    common = [*app_compile_flags(profile), *(f"-I{path}" for path in includes)]
    commands: list[list[str]] = []
    objects: list[Path] = []
    for index, source in enumerate(app.source_paths(E2E_ROOT)):
        obj = layout.objects_dir / f"{index:03d}-{source.stem}.o"
        commands.append([compiler, *common, "-c", str(source), "-o", str(obj)])
        objects.append(obj)

    library_dirs = [
        pcl.install_prefix / "lib", dependency_root / "boost/lib",
        dependency_root / "flann/lib", dependency_root / "lz4/lib",
        dependency_root / "zlib/lib",
    ]
    relative_rpath = os.path.relpath(pcl.install_prefix / "lib", layout.app_binary.parent)
    commands.append([
        compiler, *map(str, objects), *(f"-L{path}" for path in library_dirs),
        *(f"-Wl,-rpath-link={path}" for path in library_dirs),
        f"-Wl,-rpath-link={dependency_root / 'zlib/lib'}",
        f"-Wl,-rpath,$ORIGIN/{relative_rpath}",
        *app_link_libraries(profile, app.required_pcl_modules),
        "-o", str(layout.app_binary),
    ])
    return commands, objects


def build_pcl(
    profile_path: Path, *, output_root: Path, source_root: Path,
    dependency_root: Path, compiler_prefix: str, jobs: int,
) -> Path:
    """只由显式 build-pcl 调用；已有 profile 目录不复用、不覆盖。"""

    profile = load_profile(profile_path)
    for command in ("cmake", "ninja", f"{compiler_prefix}gcc", f"{compiler_prefix}g++"):
        _require_command(command)
    layout = PclBuildLayout.for_profile(output_root, profile.build_id)
    if layout.profile_root.exists() or layout.profile_root.is_symlink():
        raise BuildContractError(
            f"PCL profile directory exists; choose a new PROFILE_BUILD_ROOT: {layout.profile_root}")
    source_root = Path(source_root).resolve()
    dependency_root = Path(dependency_root).resolve()
    layout.profile_root.parent.mkdir(parents=True, exist_ok=True)
    layout.profile_root.mkdir(exist_ok=False)
    args = normalized_cmake_args(
        profile, layout, source_root=source_root,
        dependency_root=dependency_root, compiler_prefix=compiler_prefix)
    configure = ["cmake", "-S", str(source_root), "-B", str(layout.pcl_build_dir),
                 "-G", "Ninja", *args]
    install = ["cmake", "--build", str(layout.pcl_build_dir), "--target", "install",
               "--parallel", str(max(1, jobs))]
    run(configure, log=layout.profile_root / "configure.log",
        env=machine_output_environment(), cwd=E2E_ROOT,
        progress_label=f"{profile.build_id}: configure PCL", progress_activity="Configuring")
    run(install, log=layout.profile_root / "build-install.log", cwd=E2E_ROOT,
        progress_label=f"{profile.build_id}: build/install PCL", progress_activity="Building")
    if not layout.install_prefix.is_dir():
        raise BuildPrerequisiteError(f"PCL install did not create its prefix: {layout.install_prefix}")
    return layout.install_prefix


def build_application(
    profile_path: Path, *, profile_root: Path, app_root: Path, app_id: str,
    dependency_root: Path, compiler_prefix: str,
) -> Path:
    """每次编译一个新的应用目录；不创建或验证 build identity manifest。"""

    profile = load_profile(profile_path)
    app = load_app(E2E_ROOT, app_id)
    pcl = PclBuildLayout.for_profile(profile_root, profile.build_id)
    layout = ApplicationBuildLayout.for_app(
        app_root, app.app_id, profile.build_id, app.binary_name)
    if layout.application_root.exists() or layout.application_root.is_symlink():
        raise BuildContractError(
            f"application build directory exists; choose a new APP_BUILD_ROOT: "
            f"{layout.application_root}")
    dependency_root = Path(dependency_root).resolve()
    sysroot = _check_application_inputs(
        profile, app, pcl.install_prefix, dependency_root, compiler_prefix)
    layout.application_root.parent.mkdir(parents=True, exist_ok=True)
    layout.application_root.mkdir(exist_ok=False)
    layout.objects_dir.mkdir()
    layout.app_binary.parent.mkdir()
    commands, _objects = _application_commands(
        profile, pcl, layout, dependency_root, compiler_prefix, app_id)
    # One display for the whole compile loop: a six-object application used to print
    # six "[OK] compile k/6" lines, which buries the link step and the report under
    # them. The loop keeps per-translation-unit logs on disk.
    compile_commands = commands[:-1]
    display = None
    if len(compile_commands) > 1:
        from runner.console_output import ProgressDisplay

        display = ProgressDisplay(f"{profile.build_id}/{app_id}",
                                  activity="Building", phase="build")
        display.set_total(len(compile_commands))
    try:
        for index, command in enumerate(compile_commands):
            label = f"{profile.build_id}/{app_id}: compile {index + 1}/{len(compile_commands)}"
            if display is not None:
                display.advance(index, label=label)
            run(command, log=layout.objects_dir / f"compile-{index:03d}.log",
                cwd=E2E_ROOT, progress=display, progress_label=label,
                progress_activity="Building")
    except BaseException:
        if display is not None:
            display.finish(success=False)
        raise
    if display is not None:
        display.finish(success=True)
        if not display.enabled:
            print(f"[OK]   build   {profile.build_id}/{app_id}: "
                  f"{len(compile_commands)} units compiled and linked", flush=True)
    else:
        print(f"[OK]   build   {profile.build_id}/{app_id}: 1 unit compiled and linked",
              flush=True)
    # Link is the last second of a multi-minute build; its own line adds a step
    # without adding information, so it is a detail of the same compile line.
    run(commands[-1], log=layout.objects_dir / "link.log", cwd=E2E_ROOT)
    if not layout.app_binary.is_file() or not os.access(layout.app_binary, os.X_OK):
        raise BuildContractError(f"application linker did not produce an executable: {layout.app_binary}")
    runtime_dependency_closure(
        layout.app_binary, install_prefix=pcl.install_prefix,
        dependency_root=dependency_root, sysroot=sysroot,
        readelf=f"{compiler_prefix}readelf")
    return layout.app_binary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build PCL explicitly or compile one E2E application")
    commands = parser.add_subparsers(dest="command", required=True)
    pcl = commands.add_parser("build-pcl")
    pcl.add_argument("--profile", type=Path, required=True)
    pcl.add_argument("--profile-root", type=Path, required=True)
    pcl.add_argument("--source-root", type=Path, required=True)
    pcl.add_argument("--dependency-root", type=Path, required=True)
    pcl.add_argument("--compiler-prefix", required=True)
    pcl.add_argument("--jobs", type=int, default=max(1, os.cpu_count() or 1))
    app = commands.add_parser("build-app")
    app.add_argument("--profile", type=Path, required=True)
    app.add_argument("--profile-root", type=Path, required=True)
    app.add_argument("--app-root", type=Path, required=True)
    app.add_argument("--app-id", required=True)
    app.add_argument("--dependency-root", type=Path, required=True)
    app.add_argument("--compiler-prefix", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        if args.command == "build-pcl":
            path = build_pcl(
                args.profile, output_root=args.profile_root, source_root=args.source_root,
                dependency_root=args.dependency_root,
                compiler_prefix=args.compiler_prefix, jobs=args.jobs)
            payload = {"status": "ok", "exit_code": 0, "install_prefix": str(path)}
            message = f"PCL profile installed -> {path}"
        else:
            binary = build_application(
                args.profile, profile_root=args.profile_root, app_root=args.app_root,
                app_id=args.app_id, dependency_root=args.dependency_root,
                compiler_prefix=args.compiler_prefix)
            payload = {
                "status": "ok", "exit_code": 0, "app_id": args.app_id,
                "build_id": load_profile(args.profile).build_id,
                "binary_path": str(binary),
                "install_prefix": str(
                    PclBuildLayout.for_profile(args.profile_root,
                                               load_profile(args.profile).build_id).install_prefix),
            }
            from runner.console_output import display_path
            message = f"application compiled -> {display_path(binary)}"
        from runner.console_output import emit_success
        emit_success(payload, human_message=message)
        return 0
    except BuildPrerequisiteError as error:
        from runner.exit_status import EXIT_STATUSES, machine_error
        payload = machine_error("preflight_error", str(error))
        from runner.console_output import emit_error
        emit_error(payload)
        return EXIT_STATUSES["preflight_error"]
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
