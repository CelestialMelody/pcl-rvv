#!/usr/bin/env python3
"""复用已通过正确性的板卡部署，做一次有界的 PCL 显式 RVV 开关对比。"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import sys
import tempfile

from runner.console_output import ProgressDisplay, display_path, emit_step
from runner.report_notes import read_notes_for_language
from show_board_result import summarize as summarize_correctness


E2E_ROOT = Path(__file__).resolve().parents[1]
COLLECTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# The remote script announces a frame before measuring it; the pair lines that
# follow are progress, not results.
_FRAME_LINE = re.compile(r"^\[FRAME\]\s+(?P<name>[^:]+):\s+")
_PAIR_LINE = re.compile(r"^\[RUN (?P<index>\d+)/(?P<total>\d+)\]\s+(?P<frame>\S+)")


def _stream_benchmark(ssh: list[str], host: str, remote: str, script: str, *,
                      frames: int, pairs: int, progress_stream=None) -> int:
    """Run the remote measurement, turning its per-pair lines into one progress line.

    Without this, a five-frame run prints sixty lines of
    ``[RUN 3/10] frame-0002 baseline -> candidate`` and the report underneath is
    hard to find. A terminal gets a bar; a redirected log gets one line per frame.
    """

    total = max(1, frames * pairs)
    display = ProgressDisplay(f"{frames} frames x {pairs} pairs", activity="Measuring",
                              stream=progress_stream, phase="board")
    display.set_total(total)
    process = subprocess.Popen(
        [*ssh, host, remote], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(script)
    process.stdin.close()

    frame_index = 0
    current_frame: str | None = None
    remote_output: str | None = None
    try:
        for raw_line in process.stdout:
            line = raw_line.rstrip("\n")
            announce = _FRAME_LINE.match(line)
            if announce is not None:
                if current_frame is not None and not display.enabled:
                    emit_step("[OK]", "board", current_frame, detail=f"{pairs} pairs")
                current_frame = announce.group("name").strip()
                frame_index += 1
                display.advance(min(total, (frame_index - 1) * pairs), label=current_frame)
                continue
            pair = _PAIR_LINE.match(line)
            if pair is not None:
                completed = (frame_index - 1) * pairs + int(pair.group("index"))
                display.advance(min(total, completed))
                continue
            if line.startswith("[PASS]"):
                _, _, tail = line.partition("raw output:")
                remote_output = tail.strip() or None
                continue
            if line.strip():
                print(line, flush=True)
    finally:
        returncode = process.wait()
        process.stdout.close()
        if display.enabled:
            display.finish(success=returncode == 0)
        elif returncode == 0 and current_frame is not None:
            # A redirected log cannot animate a bar, so the last frame still gets a line.
            emit_step("[OK]", "board", current_frame, detail=f"{pairs} pairs")
        if returncode == 0:
            detail = f"{frame_index} frames, {frame_index * pairs} pairs measured"
            if remote_output:
                detail += f"; remote collection {remote_output}"
            emit_step("[OK]", "board", "", detail=detail)
    return returncode


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def _number(record: dict, path: tuple[str, ...], *, allow_zero: bool = False) -> float:
    value = record
    for name in path:
        value = value[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"计时字段 {'.'.join(path)} 不是数字")
    result = float(value)
    if not math.isfinite(result) or result < 0 or (result == 0 and not allow_zero):
        raise ValueError(f"计时字段 {'.'.join(path)} 必须为有限非负数")
    return result


def _arguments(path: Path) -> tuple[str | None, dict[str, str]]:
    parts = [part.decode("utf-8") for part in path.read_bytes().split(b"\0") if part]
    mode = parts.pop(0) if parts and not parts[0].startswith("--") else None
    if len(parts) % 2 or any(not parts[index].startswith("--") for index in range(0, len(parts), 2)):
        raise ValueError(f"部署参数格式错误: {path}")
    return mode, dict(zip(parts[::2], parts[1::2]))


BANNER_WIDTH = 78
NOTE_WIDTH = 96
CONTEXT_KEY_WIDTH = 12

# The wording lives in one place so the English and Chinese reports stay in step.
# English is the default because the report is quoted in commits and upstream notes.
REPORT_TEXT = {
    "en": {
        "subtitle": "PCL explicit RVV on/off   board paired measurement",
        "context": "Context",
        "board": "board",
        "args": "args",
        "metric": "metric",
        "scope": "scope",
        "per_frame": "Per-frame",
        "components": "Components",
        "note": "Note",
        "columns": ("frame", "baseline (ms)", "RVV (ms)", "speedup", "pair range", "direction"),
        "args_value": "{frames} frames, {warmups} warmups, {pairs} pairs",
        "metric_value": "full_e2e_ms (application internal timing)",
        "scope_value": "synthetic input; build-switch increment only",
        "component_line": "  {frame} {name}: {left:.3f} / {right:.3f} ms = {ratio} (range {spread})",
    },
    "zh": {
        "subtitle": "PCL 显式 RVV 开/关   板卡配对测量",
        "context": "上下文",
        "board": "板卡",
        "args": "参数",
        "metric": "指标",
        "scope": "范围",
        "per_frame": "逐帧结果",
        "components": "组件",
        "note": "说明",
        "columns": ("帧", "baseline（ms）", "RVV（ms）", "加速比", "配对范围", "方向"),
        "args_value": "{frames} 帧、{warmups} 次预热、{pairs} 对",
        "metric_value": "full_e2e_ms（应用内部计时）",
        "scope_value": "合成输入；仅构建开关增量",
        "component_line": "  {frame} {name}: {left:.3f} / {right:.3f} ms = {ratio}（配对范围 {spread}）",
    },
}


def _wrap(text: str, width: int = NOTE_WIDTH, indent: str = "    ") -> list[str]:
    words = text.split()
    lines, current = [], "  • "
    for word in words:
        candidate = current if current.endswith(" ") else current + " "
        candidate += word
        if len(candidate) <= width or current == "  • ":
            current = candidate
        else:
            lines.append(current)
            current = indent + word
    lines.append(current)
    return lines


def _render_report(*, app_id: str, frames: list[dict], details: list[str],
                   pairs: int, warmups: int, lang: str, color: bool = False,
                   notes: list[str] | None = None) -> str:
    """Render the report in the workbench layout: banner, Context, tables, Note.

    The text is the artifact: it is written to ``report.txt`` and the terminal only
    prints that file, so a reader who saves the log has the same document.
    """

    from runner.console_output import ACCENT, BOLD, MUTED, RVV, STD, WARN, style

    def paint(value: str, *codes: str) -> str:
        return style(value, *codes, color=color)

    text = REPORT_TEXT.get(lang) or REPORT_TEXT["en"]
    rule = paint("=" * BANNER_WIDTH, MUTED)
    lines = [rule,
             paint(f" {app_id}", BOLD) + paint(f"   {text['subtitle']}", MUTED),
             rule, ""]

    lines.append(paint(text["context"], BOLD))
    context = (
        (text["args"], text["args_value"].format(frames=len(frames), warmups=warmups,
                                                 pairs=pairs)),
        (text["metric"], text["metric_value"]),
        (text["scope"], text["scope_value"]),
    )
    for key, value in context:
        lines.append(f"  {paint(f'{key:<{CONTEXT_KEY_WIDTH}}', MUTED)}{value}")
    lines.append("")

    lines.append(paint(text["per_frame"], BOLD))
    rows = [(text["columns"][0], text["columns"][1], text["columns"][2],
             text["columns"][3], text["columns"][4], text["columns"][5])]
    for frame in frames:
        rows.append((frame["frame_id"], f"{frame['baseline_median_ms']:.3f}",
                     f"{frame['rvv_median_ms']:.3f}", f"{frame['speedup']:.3f}x",
                     f"{min(frame['pair_speedups']):.3f}-{max(frame['pair_speedups']):.3f}x",
                     frame["direction"]))
    widths = [max(len(row[index]) for row in rows) for index in range(len(rows[0]))]
    aligns = "lrrrll"
    # Column tints mirror the workbench: baseline neutral, RVV blue, emphasis red.
    tints = ((), (STD,), (RVV,), (ACCENT,), (), ())
    for index, row in enumerate(rows):
        cells = []
        for col, cell in enumerate(row):
            padded = (cell.rjust(widths[col]) if aligns[col] == "r"
                      else cell.ljust(widths[col]))
            if index == 0:
                cells.append(paint(padded, MUTED))
            elif col == 5:  # direction: amber when the pairs disagree
                codes = WARN if cell == "MIXED" else tints[col]
                cells.append(paint(padded, *codes) if codes else padded)
            else:
                cells.append(paint(padded, *tints[col]) if tints[col] else padded)
        lines.append("  " + " | ".join(cells).rstrip())
        if index == 0:
            lines.append("  " + paint("-+-".join("-" * width for width in widths), MUTED))
    lines.append("")

    if details:
        lines.append(paint(text["components"], BOLD))
        lines.extend(details)
        lines.append("")

    lines.append(paint(text["note"], BOLD))
    for note in notes or []:
        lines.extend(_wrap(note))
    lines.append("")
    return "\n".join(lines)


def analyze(collection: Path, deployment: Path, app_id: str,
            pairs: int, warmups: int = 0, lang: str = "en",
            notes: list[str] | None = None) -> tuple[str, dict]:
    order = _rows(deployment / "order.tsv")
    frames = [row for row in order if row["pair_index"] == "0" and row["side"] == "baseline"]
    if not frames:
        raise ValueError("the deployment order table has no measurable frame")
    status = _rows(collection / "run-status.tsv")
    measurements: dict[tuple[str, int, str], dict[str, float]] = {}
    metric_paths = {"full_e2e_ms": ("full_e2e_ms",)}
    if app_id == "lidar_ground_cluster":
        metric_paths["compute_only_ms"] = ("compute_only_ms",)
    else:
        metric_paths["registration_total_ms"] = ("registration_total_ms",)
        metric_paths["pcl_call_ms"] = ("attribution_ms", "pcl_call_ms")
    expected_frames = {row["frame_id"] for row in frames}
    expected_inputs = {row["frame_id"]: _arguments(deployment / row["args_file"])
                       for row in frames}
    for row in status:
        if row["phase"] != "measure":
            continue
        frame, side, index = row["frame_id"], row["side"], int(row["pair_index"])
        key = (frame, index, side)
        if (frame not in expected_frames or side not in {"baseline", "candidate"} or
                not 1 <= index <= pairs or key in measurements or row["exit_code"] != "0" or
                row["timed_out"] != "false"):
            raise ValueError(f"failed or duplicated measurement: {frame} pair={index} side={side}")
        path = collection / row["stdout_path"]
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) != 1:
            raise ValueError(f"application output is not one-line JSONL: {path}")
        record = json.loads(lines[0])
        if record.get("dataset_id") != row["dataset_id"] or record.get("status") not in {
                "success", "estimated"}:
            raise ValueError(f"application output identity/status does not match this run: {path}")
        mode, expected = expected_inputs[frame]
        if (record.get("source_sha256") != expected.get("--source-sha256") or
                (app_id == "lidar_ground_cluster" and record.get("frame_id") != frame) or
                (app_id == "scan_odometry" and
                 (record.get("frame_pair_id") != expected.get("--frame-pair-id") or
                  record.get("mode") != mode))):
            raise ValueError(f"application output does not match the deployed frame: {path}")
        measurements[key] = {
            name: _number(record, field, allow_zero=name != "full_e2e_ms")
            for name, field in metric_paths.items()}

    columns = ("frame", "baseline(ms)", "RVV(ms)", "speedup", "pair range", "direction")
    table = ["  ".join(f"{item:<17}" for item in columns)]
    details: list[str] = []
    summary_frames = []
    for row in frames:
        frame = row["frame_id"]
        values = []
        for index in range(1, pairs + 1):
            try:
                baseline = measurements[(frame, index, "baseline")]
                candidate = measurements[(frame, index, "candidate")]
            except KeyError as error:
                raise ValueError(f"{frame} is missing baseline/RVV pair {index}") from error
            values.append((baseline, candidate))
        b = [item[0]["full_e2e_ms"] for item in values]
        c = [item[1]["full_e2e_ms"] for item in values]
        ratios = [left / right for left, right in zip(b, c)]
        speedup = statistics.median(b) / statistics.median(c)
        faster, slower = sum(v > 1 for v in ratios), sum(v < 1 for v in ratios)
        direction = "FASTER" if faster == pairs else "SLOWER" if slower == pairs else "MIXED"
        table.append("  ".join(f"{item:<17}" for item in (
            frame, f"{statistics.median(b):.3f}", f"{statistics.median(c):.3f}",
            f"{speedup:.3f}x", f"{min(ratios):.3f}-{max(ratios):.3f}x", direction)))
        components = {}
        for name in metric_paths:
            if name == "full_e2e_ms":
                continue
            left = statistics.median(item[0][name] for item in values)
            right = statistics.median(item[1][name] for item in values)
            component_pairs = [item[0][name] / item[1][name] for item in values
                               if item[1][name] > 0]
            components[name] = {"baseline_ms": left, "rvv_ms": right,
                                "speedup": left / right if right > 0 else None,
                                "pair_speedups": component_pairs}
            ratio = f"{left/right:.3f}x" if right > 0 else "n/a"
            spread = (f"{min(component_pairs):.3f}-{max(component_pairs):.3f}x"
                      if component_pairs else "n/a")
            details.append(REPORT_TEXT[lang if lang in REPORT_TEXT else "en"][
                "component_line"].format(frame=frame, name=name, left=left,
                                         right=right, ratio=ratio, spread=spread))
        summary_frames.append({"frame_id": frame, "baseline_median_ms": statistics.median(b),
                               "rvv_median_ms": statistics.median(c), "speedup": speedup,
                               "pair_speedups": ratios, "direction": direction,
                               "components": components})
    text = _render_report(
        app_id=app_id, frames=summary_frames, details=details, pairs=pairs,
        warmups=warmups, lang=lang, notes=notes)
    return text, {"app_id": app_id, "metric": "full_e2e_ms", "pairs": pairs,
                  "frames": summary_frames,
                  "component_lines": details,
                  "scope": "synthetic target-board paired measurement"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在已有部署上测量 PCL 显式 RVV 增量收益")
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--benchmark-id", required=True)
    parser.add_argument("--local-deployment", type=Path, required=True)
    parser.add_argument("--local-output", type=Path, required=True)
    parser.add_argument("--remote-deployment", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--binary-name", required=True)
    parser.add_argument("--ssh-command", required=True)
    parser.add_argument("--rsync", default="rsync")
    parser.add_argument("--cpu-list", default="1")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--lang", choices=("en", "zh"), default="en",
                        help="report language; the terminal prints the same file")
    args = parser.parse_args(argv)
    try:
        if not COLLECTION_ID.fullmatch(args.benchmark_id) or not COLLECTION_ID.fullmatch(args.deployment_id):
            raise ValueError("deployment/benchmark ID may contain only letters, digits, dot, underscore or hyphen")
        if not 1 <= args.pairs <= 50 or not 0 <= args.warmups <= 20:
            raise ValueError("pairs must be 1-50 and warmups 0-20")
        deployment = args.local_deployment.resolve()
        output = args.local_output.absolute()
        if output.exists() or output.is_symlink():
            raise ValueError(f"measurement directory already exists: {output}")
        correctness = (E2E_ROOT / "log/board" / args.app_id / args.deployment_id /
                       f"{args.deployment_id}-correctness/correctness-report.jsonl")
        rows, app_id = summarize_correctness(correctness)
        if app_id != args.app_id or not all(passed for _, passed, _ in rows):
            raise ValueError("the deployment's board correctness report has failures")
        if not (deployment / "order.tsv").is_file():
            raise ValueError(f"local deployment tree is missing: {deployment}")
        output.parent.mkdir(parents=True, exist_ok=True)
        script = (E2E_ROOT / "scripts/run_board_benchmark.sh").read_text(encoding="utf-8")
        remote_args = ["--order-table", "order.tsv", "--output-root", "output",
                       "--collection-id", args.benchmark_id,
                       "--baseline-binary", f"bin/baseline/{args.binary_name}",
                       "--candidate-binary", f"bin/candidate/{args.binary_name}",
                       "--baseline-library-path", "lib/baseline",
                       "--candidate-library-path", "lib/candidate",
                       "--cpu-list", args.cpu_list, "--pairs", str(args.pairs),
                       "--warmups", str(args.warmups)]
        remote = "cd " + shlex.quote(args.remote_deployment) + " && bash -s -- " + shlex.join(remote_args)
        ssh = shlex.split(args.ssh_command)
        emit_step("[INFO]", "board", f"{args.app_id}/{args.deployment_id}",
                  detail=f"{len(rows)} frames, {args.warmups} warmups, {args.pairs} pairs")
        returncode = _stream_benchmark(
            ssh, f"{args.user}@{args.host}", remote, script,
            frames=len(rows), pairs=args.pairs)
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.fetch-", dir=output.parent))
        source = (f"{args.user}@{args.host}:" +
                  f"{args.remote_deployment}/output/{args.benchmark_id}/")
        fetched = subprocess.run([args.rsync, "-e", args.ssh_command, "--archive",
                                  source, str(staging) + "/"], check=False)
        if fetched.returncode:
            raise RuntimeError(f"fetch failed; staging directory: {staging}")
        from generate_evidence_manifest import publish_directory
        if returncode:
            publish_directory(staging=staging, output=output)
            raise RuntimeError(f"board measurement failed (exit={returncode}); raw output: {output}")
        try:
            from runner.console_output import color_enabled
            notes = read_notes_for_language(
                E2E_ROOT / "config", lang=args.lang, role="board",
                values={"pairs": args.pairs, "warmups": args.warmups,
                        "frames": len(rows), "app_id": args.app_id},
                extra_paths=[E2E_ROOT / "apps" / args.app_id /
                             f"bench-notes.{args.lang}.txt"])
            report, summary = analyze(staging, deployment, args.app_id, args.pairs,
                                      warmups=args.warmups, lang=args.lang, notes=notes)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            publish_directory(staging=staging, output=output)
            raise ValueError(f"summary failed: {error}; raw output: {output}") from error
        summary.update({"notes": list(notes or []),
                        "deployment_id": args.deployment_id,
                        "benchmark_id": args.benchmark_id, "warmups": args.warmups,
                        "report_language": args.lang,
                        "decision_bucket": "descriptive_only", "rerun_budget": 0})
        # The saved copy is always plain: an artifact must not carry escape codes.
        (staging / "report.txt").write_text(report, encoding="utf-8")
        (staging / "summary.json").write_text(json.dumps(summary, ensure_ascii=False,
                                                          indent=2) + "\n", encoding="utf-8")
        publish_directory(staging=staging, output=output)
        if color_enabled(sys.stdout):
            # Re-render for the terminal; the file keeps the plain copy.
            print(_render_report(
                app_id=args.app_id, frames=summary["frames"],
                details=summary.get("component_lines", []), pairs=args.pairs,
                warmups=args.warmups, lang=args.lang, color=True,
                notes=summary.get("notes", [])), end="")
        else:
            print(report, end="" if report.endswith("\n") else "\n")
        emit_step("[OK]", "report", display_path(output / "report.txt"),
                  detail=f"summary={display_path(output / 'summary.json')}")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
