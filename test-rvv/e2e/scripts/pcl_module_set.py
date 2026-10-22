"""解析 PCL module set（模块集合）并验证依赖闭包。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from jsonschema import Draft202012Validator
import yaml

try:
    from .build_support import BuildContractError
except ImportError:
    from build_support import BuildContractError


# 这里是 PCL 可配置模块的名称与依赖图，不是某个 profile 的模块选择。
# 真正的选择只存在于 config/pcl-module-sets/*.yaml。
MODULE_DEPENDENCIES: Mapping[str, tuple[str, ...]] = {
    "2d": ("common", "filters"),
    "common": (),
    "features": ("2d", "common", "filters", "kdtree", "octree", "search"),
    "filters": ("common", "kdtree", "octree", "sample_consensus", "search"),
    "geometry": ("common",),
    "io": ("common", "octree"),
    "kdtree": ("common",),
    "keypoints": ("common", "features", "filters", "kdtree", "octree", "search"),
    "ml": ("common",),
    "octree": ("common",),
    "outofcore": ("common", "filters", "io", "octree"),
    "people": ("common", "filters", "geometry", "io", "kdtree", "octree", "sample_consensus", "search", "segmentation", "visualization"),
    "recognition": ("common", "features", "filters", "io", "kdtree", "ml", "octree", "registration", "sample_consensus", "search"),
    "registration": ("common", "features", "filters", "kdtree", "octree", "sample_consensus", "search"),
    "sample_consensus": ("common", "search"),
    "search": ("common", "kdtree", "octree"),
    "segmentation": ("common", "features", "filters", "geometry", "kdtree", "ml", "octree", "sample_consensus", "search"),
    "simulation": ("common", "features", "filters", "geometry", "io", "kdtree", "octree", "search", "surface", "visualization"),
    "stereo": ("common", "io"),
    "surface": ("common", "kdtree", "octree", "search"),
    "tracking": ("common", "filters", "kdtree", "octree", "search"),
    "visualization": ("common", "geometry", "io", "kdtree", "octree", "search"),
}


@dataclass(frozen=True)
class PclModuleSet:
    module_set_id: str
    modules: tuple[str, ...]

    @property
    def missing_dependencies(self) -> tuple[str, ...]:
        selected = set(self.modules)
        missing = {
            dependency
            for module in self.modules
            for dependency in MODULE_DEPENDENCIES[module]
            if dependency not in selected
        }
        return tuple(sorted(missing))

    def cmake_args(self) -> tuple[str, ...]:
        selected = set(self.modules)
        return tuple(
            f"-DBUILD_{module}={'ON' if module in selected else 'OFF'}"
            for module in sorted(MODULE_DEPENDENCIES)
        )

def load_module_set(path: Path, *, schema_path: Path | None = None) -> PclModuleSet:
    path = Path(path).resolve()
    schema_path = (Path(schema_path).resolve() if schema_path is not None else
                   path.parents[1] / "schema/pcl-module-set.schema.yaml")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        schema = yaml.safe_load(schema_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise BuildContractError(f"cannot read PCL module set/schema: {error}") from error
    if not isinstance(raw, dict):
        raise BuildContractError("PCL module set top level must be an object")
    errors = sorted(Draft202012Validator(schema).iter_errors(raw),
                    key=lambda error: list(error.absolute_path))
    if errors:
        details = "; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
            for error in errors
        )
        raise BuildContractError(f"PCL module set schema validation failed: {details}")
    modules = raw["modules"]
    if len(modules) != len(set(modules)):
        raise BuildContractError("PCL module set contains duplicate modules")
    unknown = sorted(set(modules) - set(MODULE_DEPENDENCIES))
    if unknown:
        raise BuildContractError("PCL module set contains unknown modules: " + ", ".join(unknown))
    ordered = tuple(sorted(modules))
    result = PclModuleSet(
        module_set_id=raw["module_set_id"], modules=ordered,
    )
    if result.missing_dependencies:
        raise BuildContractError(
            "PCL module set dependency closure is incomplete: " +
            ", ".join(result.missing_dependencies))
    return result
