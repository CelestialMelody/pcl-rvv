"""共享 adapter consumer helpers。

这些 helper 只组装公共 FrameIdentity、生命周期和临时字节边界；输出字段、性能
计时和 correctness 判定都由选中应用的 RuntimeAdapter 负责。
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any, Mapping

from .app_registry import FrameIdentity, RuntimeAdapter


def _json_value(value: Any) -> Any:
    """把冻结的 Mapping/tuple 还原为 JSON 可序列化容器。"""

    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def parse_mapping(
    raw: Mapping[str, Any], *, adapter: RuntimeAdapter, identity: FrameIdentity,
) -> Any:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".jsonl") as stream:
        stream.write(json.dumps(_json_value(raw), ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        return adapter.parse_output(Path(stream.name), identity)


def identity_for_mapping(
    raw: Mapping[str, Any], *, app_id: str, case: str, run_id: str, side: str,
    mode: str,
) -> FrameIdentity:
    dataset_id = raw.get("dataset_id")
    frame_id = raw.get("frame_id") or raw.get("frame_pair_id")
    source_sha256 = raw.get("source_sha256")
    if not all(isinstance(value, str) and value for value in
               (dataset_id, frame_id, source_sha256)):
        raise ValueError("output mapping has incomplete frame identity")
    return FrameIdentity(
        app_id=app_id, dataset_id=dataset_id, frame_id=frame_id,
        source_sha256=source_sha256, case=case, mode=mode,
        run_id=run_id, side=side,
    )


def parse_frame_execution(
    frame: Any, *, resolved: Any, adapter: RuntimeAdapter,
    app_id: str, run_id: str, side: str,
) -> Any:
    raw = frame.parsed_json
    if not isinstance(raw, Mapping):
        raise ValueError("frame execution has no parsed output")
    mode = str(resolved.experiment.get("mode") or
               resolved.dataset.get("adapter") or "runtime")
    identity = identity_for_mapping(
        raw, app_id=app_id, case=str(resolved.experiment.get("experiment_id", "correctness")),
        run_id=run_id, side=side, mode=mode)
    return parse_mapping(raw, adapter=adapter, identity=identity)
