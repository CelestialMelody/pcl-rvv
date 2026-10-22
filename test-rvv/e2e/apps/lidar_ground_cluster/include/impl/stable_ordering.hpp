#pragma once

// 本文件只负责规范化排序。它不决定 PCL 的分割或聚类结果，只消除容器遍历
// 次序对 JSONL 与指纹的影响。

#include <algorithm>

#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {

struct StableClusterLess {
  bool operator()(const ClusterResult& lhs, const ClusterResult& rhs) const {
    if (lhs.members != rhs.members) {
      return std::lexicographical_compare(
          lhs.members.begin(), lhs.members.end(), rhs.members.begin(),
          rhs.members.end());
    }
    return lhs.centroid < rhs.centroid;
  }
};

inline void sortCanonicalResult(FrameResult& result) {
  std::sort(result.cleaned_source_point_ids.begin(),
            result.cleaned_source_point_ids.end());
  std::sort(result.roi_source_point_ids.begin(),
            result.roi_source_point_ids.end());
  std::sort(result.voxel_provenance.begin(), result.voxel_provenance.end(),
            [](const VoxelRecord& lhs, const VoxelRecord& rhs) {
              return lhs.key < rhs.key;
            });
  for (VoxelRecord& voxel : result.voxel_provenance) {
    std::sort(voxel.contributors.begin(), voxel.contributors.end());
  }
  std::sort(result.ground_mask.begin(), result.ground_mask.end(),
            [](const GroundMaskRecord& lhs, const GroundMaskRecord& rhs) {
              return lhs.key < rhs.key;
            });
  for (ClusterResult& cluster : result.clusters) {
    std::sort(cluster.members.begin(), cluster.members.end());
  }
  std::sort(result.clusters.begin(), result.clusters.end(), StableClusterLess{});
}

}  // namespace lidar_ground_cluster
