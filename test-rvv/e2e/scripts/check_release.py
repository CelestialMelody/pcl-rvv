#!/usr/bin/env python3
"""Validate the Git-visible LiDAR E2E release candidate."""

from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from urllib.parse import unquote


DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROJECT_ROOT = PurePosixPath("test-rvv/e2e")

REQUIRED_FILES = (
    "README.md",
    "README.zh.md",
    "doc/harness-architecture.zh.md",
    "doc/harness-contract-reference.zh.md",
    "doc/configuration.zh.md",
    "doc/data-sources.zh.md",
    "doc/test-programs.zh.md",
    "doc/testing.zh.md",
    "doc/benchmark.zh.md",
    "doc/results.zh.md",
)

IGNORE_PROBES = (
    "build/probe.txt",
    "log/probe.txt",
    "tmp/probe.txt",
    "data/generated/probe.txt",
    "config.mk",
    "runner/__pycache__/probe.pyc",
)

MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
PROCESS_MARKERS = (
    re.compile(r"\btask[ _-]*\d+\b", re.IGNORECASE),
    re.compile(r"任务\s*\d+"),
    re.compile(r"\bfix[-_]?\d+\b", re.IGNORECASE),
    re.compile(r"\bP\d+\b"),
)
PRIVATE_PATH = re.compile(
    r"(?<![A-Za-z0-9._~+-])/(?:home|Users)/"
    r"[^\s`'\"<>()（）\[\]【】{}，。；！？：、,;]+",
    re.MULTILINE,
)
PRIVATE_IPV4 = re.compile(
    r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|"
    r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b"
)


def _git(repo_root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *arguments],
        check=False,
        capture_output=True,
        text=True,
    )


def candidate_files(repo_root: Path, project_root: PurePosixPath) -> tuple[str, ...]:
    result = _git(
        repo_root,
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        project_root.as_posix(),
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git candidate enumeration failed")
    return tuple(sorted(line for line in result.stdout.splitlines() if line))


def _project_relative(path: str, project_root: PurePosixPath) -> PurePosixPath:
    return PurePosixPath(path).relative_to(project_root)


def _forbidden_candidate(relative: PurePosixPath) -> str | None:
    parts = relative.parts
    if any(part in {"build", "log", ".local", "__pycache__", ".pytest_cache"} for part in parts):
        return "generated or local-only directory"
    if parts[:2] == ("data", "generated"):
        return "generated dataset"
    if relative.name == "config.mk":
        return "local configuration"
    if relative.suffix == ".pyc" or relative.name.startswith(".coverage"):
        return "generated Python artifact"
    return None


def _text(path: Path) -> str | None:
    payload = path.read_bytes()
    if b"\0" in payload:
        return None
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _content_errors(relative: PurePosixPath, content: str) -> list[str]:
    findings: list[str] = []
    for pattern in PROCESS_MARKERS:
        match = pattern.search(content)
        if match:
            findings.append(f"internal process marker: {match.group(0)!r}")
            break
    match = PRIVATE_PATH.search(content)
    if match:
        findings.append(f"private absolute path: {match.group(0).strip()!r}")
    match = PRIVATE_IPV4.search(content)
    if match:
        findings.append(f"private IPv4 address: {match.group(0)!r}")
    return findings


def _link_target(raw_target: str) -> str | None:
    target = raw_target.strip()
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")]
    elif " " in target:
        target = target.split(" ", 1)[0]
    target = unquote(target)
    if not target or target.startswith("#"):
        return None
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
        return None
    return target.split("#", 1)[0]


def _markdown_errors(
    path: Path, relative: PurePosixPath, content: str,
    *, repo_root: Path, project_root: PurePosixPath,
    candidate_set: set[str],
) -> list[str]:
    """链接目标必须既存在、又能随发布树一起发布。

    只检查 ``exists()`` 会让结论随本机日志是否被清理而反转：目标在
    ``log/**``、``build/**``、``tmp/**`` 等被忽略目录中时，本机存在就通过、
    清理后就报错，而发布树里它从来都不存在。因此这里对位于仓库内、但被
    git 忽略的目标一律判错，不依赖本机文件当前是否还在。
    """

    findings: list[str] = []
    for match in MARKDOWN_LINK.finditer(content):
        target = _link_target(match.group(1))
        if not target:
            continue
        resolved = (path.parent / target).resolve()
        if not resolved.exists():
            findings.append(f"{relative.as_posix()}: {target}")
            continue
        try:
            repository_path = resolved.relative_to(repo_root).as_posix()
        except ValueError:
            continue
        if repository_path not in candidate_set:
            findings.append(
                f"{relative.as_posix()}: {target} "
                f"(target is not published; ignored by git)")
    return findings


def inspect_release(repo_root: Path, project_root: PurePosixPath) -> dict[str, object]:
    candidates = candidate_files(repo_root, project_root)
    candidate_set = set(candidates)
    project_path = repo_root / project_root
    errors: list[dict[str, str]] = []

    for required in REQUIRED_FILES:
        repository_path = (project_root / required).as_posix()
        if repository_path not in candidate_set:
            errors.append(
                {
                    "category": "missing_required_file",
                    "path": repository_path,
                    "detail": "required public document is absent or ignored",
                }
            )

    for candidate in candidates:
        relative = _project_relative(candidate, project_root)
        reason = _forbidden_candidate(relative)
        if reason:
            errors.append(
                {
                    "category": "forbidden_path",
                    "path": candidate,
                    "detail": reason,
                }
            )
        path = repo_root / candidate
        content = _text(path)
        if content is None:
            continue
        for detail in _content_errors(relative, content):
            errors.append(
                {"category": "forbidden_content", "path": candidate, "detail": detail}
            )
        if relative.suffix == ".md":
            for detail in _markdown_errors(
                path, relative, content,
                repo_root=repo_root, project_root=project_root,
                candidate_set=candidate_set,
            ):
                errors.append(
                    {
                        "category": "broken_markdown_link",
                        "path": candidate,
                        "detail": detail,
                    }
                )

    for probe in IGNORE_PROBES:
        repository_path = (project_root / probe).as_posix()
        result = _git(repo_root, "check-ignore", "-q", "--no-index", repository_path)
        if result.returncode != 0:
            errors.append(
                {
                    "category": "missing_ignore_rule",
                    "path": repository_path,
                    "detail": "local or generated path is not ignored",
                }
            )

    errors.sort(key=lambda item: (item["category"], item["path"], item["detail"]))
    return {
        "schema_version": 1,
        "status": "passed" if not errors else "failed",
        "candidate_count": len(candidates),
        "errors": errors,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate the Git-visible LiDAR E2E release candidate.")
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_REPO_ROOT)
    parser.add_argument("--project-root", default=DEFAULT_PROJECT_ROOT.as_posix())
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo_root.resolve()
    project_root = PurePosixPath(args.project_root)
    try:
        payload = inspect_release(repo_root, project_root)
    except (OSError, RuntimeError, ValueError) as error:
        payload = {
            "schema_version": 1,
            "status": "failed",
            "candidate_count": 0,
            "errors": [
                {
                    "category": "inspection_error",
                    "path": project_root.as_posix(),
                    "detail": str(error),
                }
            ],
        }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
