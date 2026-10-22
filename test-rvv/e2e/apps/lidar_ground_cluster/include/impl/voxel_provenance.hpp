#pragma once

// 本文件把经过清理和 ROI 的源点逐个送回 PCL VoxelGrid 的叶布局查询接口。
// 叶布局只给出“网格坐标 -> 输出质心索引”；贡献源点列表由这里显式建立。

#include <pcl/filters/voxel_grid.h>

#include <algorithm>
#include <map>
#include <string>
#include <vector>

#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {

struct ProvenanceResult {
  ErrorStatus status;
  std::vector<VoxelRecord> voxels;
};

inline ProvenanceResult buildVoxelProvenance(
    const pcl::PointCloud<pcl::PointXYZI>& retained_cloud,
    const std::vector<std::uint64_t>& source_point_ids,
    const pcl::VoxelGrid<pcl::PointXYZI>& voxel_grid,
    std::size_t output_size) {
  if (retained_cloud.size() != source_point_ids.size()) {
    return {ErrorStatus::error(ErrorCode::FrameContractViolation,
                               "ROI point count and source point identity count are inconsistent"),
            {}};
  }

  std::vector<VoxelRecord> by_centroid(output_size);
  std::vector<bool> assigned(output_size, false);
  std::map<VoxelKey, std::size_t> key_to_centroid;
  for (std::size_t index = 0; index < retained_cloud.size(); ++index) {
    const auto& point = retained_cloud[index];
    const Eigen::Vector3i grid =
        voxel_grid.getGridCoordinates(point.x, point.y, point.z);
    const int centroid = voxel_grid.getCentroidIndexAt(grid);
    if (centroid < 0 || static_cast<std::size_t>(centroid) >= output_size) {
      return {ErrorStatus::error(
                  ErrorCode::VoxelMappingFailure,
                  "PCL leaf layout cannot map a retained source point to an output centroid: source_point_id=" +
                      std::to_string(source_point_ids[index])),
              {}};
    }
    const VoxelKey key{grid.x(), grid.y(), grid.z()};
    const std::size_t centroid_index = static_cast<std::size_t>(centroid);
    const auto [entry, inserted] = key_to_centroid.emplace(key, centroid_index);
    if (!inserted && entry->second != centroid_index) {
      return {ErrorStatus::error(
                  ErrorCode::VoxelMappingFailure,
                  "the same PCL voxel_key maps to multiple output centroids"),
              {}};
    }
    if (!assigned[centroid_index]) {
      by_centroid[centroid_index] = {key, centroid_index, {}};
      assigned[centroid_index] = true;
    } else if (!(by_centroid[centroid_index].key == key)) {
      return {ErrorStatus::error(
                  ErrorCode::VoxelMappingFailure,
                  "one output centroid corresponds to multiple PCL voxel_keys"),
              {}};
    }
    by_centroid[centroid_index].contributors.push_back(
        source_point_ids[index]);
  }

  for (std::size_t centroid = 0; centroid < output_size; ++centroid) {
    if (!assigned[centroid] || by_centroid[centroid].contributors.empty()) {
      return {ErrorStatus::error(ErrorCode::VoxelMappingFailure,
                                 "a PCL output centroid has no contributing source point"),
              {}};
    }
    std::sort(by_centroid[centroid].contributors.begin(),
              by_centroid[centroid].contributors.end());
  }
  std::sort(by_centroid.begin(), by_centroid.end(),
            [](const VoxelRecord& lhs, const VoxelRecord& rhs) {
              return lhs.key < rhs.key;
            });
  return {ErrorStatus::success(), std::move(by_centroid)};
}

}  // namespace lidar_ground_cluster
