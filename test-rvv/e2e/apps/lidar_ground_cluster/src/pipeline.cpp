#include "lidar_ground_cluster/pipeline.h"

#include <pcl/common/centroid.h>
#include <pcl/common/common.h>
#include <pcl/filters/voxel_grid.h>
#include <pcl/search/kdtree.h>
#include <pcl/segmentation/extract_clusters.h>
#include <pcl/segmentation/sac_segmentation.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <set>
#include <stdexcept>
#include <unordered_map>
#include <utility>

#include "impl/stable_ordering.hpp"
#include "impl/voxel_provenance.hpp"

namespace lidar_ground_cluster {
namespace {

using Clock = std::chrono::steady_clock;

double elapsedMilliseconds(Clock::time_point start, Clock::time_point end) {
  const double value =
      std::chrono::duration<double, std::milli>(end - start).count();
  return std::max(value, std::numeric_limits<double>::epsilon());
}

ErrorStatus validateConfig(const PipelineConfig& config) {
  const RoiConfig& roi = config.roi;
  const bool finite_roi =
      std::isfinite(roi.min_x) && std::isfinite(roi.max_x) &&
      std::isfinite(roi.min_y) && std::isfinite(roi.max_y) &&
      std::isfinite(roi.min_z) && std::isfinite(roi.max_z);
  if (!finite_roi || roi.min_x > roi.max_x || roi.min_y > roi.max_y ||
      roi.min_z > roi.max_z || !std::isfinite(config.leaf_size) ||
      config.leaf_size <= 0.0F ||
      !std::isfinite(config.sac_distance_threshold) ||
      config.sac_distance_threshold <= 0.0 || config.sac_max_iterations <= 0 ||
      !std::isfinite(config.cluster_tolerance) ||
      config.cluster_tolerance <= 0.0 || config.cluster_min_size == 0 ||
      config.cluster_min_size > config.cluster_max_size ||
      config.cluster_max_size >
          static_cast<std::size_t>(
              std::numeric_limits<pcl::uindex_t>::max()) ||
      config.sac_model != SacModel::Plane ||
      config.sac_method != SacMethod::Ransac ||
      config.sac_seed_policy != SacSeedPolicy::PclFixed12345) {
    return ErrorStatus::error(ErrorCode::InvalidArgument,
                              "PipelineConfig field is invalid or not part of the frozen algorithm");
  }
  return ErrorStatus::success();
}

bool inRoi(const pcl::PointXYZI& point, const RoiConfig& roi) {
  return point.x >= roi.min_x && point.x <= roi.max_x &&
         point.y >= roi.min_y && point.y <= roi.max_y &&
         point.z >= roi.min_z && point.z <= roi.max_z;
}

void requireFinite(const Eigen::Vector4f& value, const char* name) {
  if (!value.allFinite()) {
    throw std::runtime_error(std::string(name) + " returned a non-finite vector");
  }
}

void requireFinite(const Eigen::Matrix3f& value, const char* name) {
  if (!value.allFinite()) {
    throw std::runtime_error(std::string(name) + " returned a non-finite matrix");
  }
}

void normalizePlane(std::array<double, 4>& plane) {
  constexpr double kDirectionNearZero = 1.0e-12;
  const double norm =
      std::sqrt(plane[0] * plane[0] + plane[1] * plane[1] +
                plane[2] * plane[2]);
  if (!std::isfinite(norm) || norm <= std::numeric_limits<double>::epsilon()) {
    throw std::runtime_error("SAC returned degenerate plane coefficients");
  }
  for (double& value : plane) value /= norm;
  const bool flip = plane[2] < -kDirectionNearZero ||
                    (std::abs(plane[2]) <= kDirectionNearZero &&
                     plane[1] < -kDirectionNearZero) ||
                    (std::abs(plane[2]) <= kDirectionNearZero &&
                     std::abs(plane[1]) <= kDirectionNearZero &&
                     plane[0] < -kDirectionNearZero);
  if (flip) {
    for (double& value : plane) value = -value;
  }
}

FrameResult failure(const FrameInput& input, ErrorCode code,
                    const std::string& message, Clock::time_point compute_start,
                    TimingMode timing_mode) {
  FrameResult result;
  result.metadata = input.metadata;
  result.timing_mode = timing_mode;
  result.input_point_count = input.cloud ? input.cloud->size() : 0;
  result.status = ErrorStatus::error(code, message);
  result.timings.compute_only_ms =
      elapsedMilliseconds(compute_start, Clock::now());
  return result;
}

}  // namespace

FrameResult LidarPipeline::run(const FrameInput& input,
                               const PipelineConfig& config,
                               TimingMode timing_mode) const {
  const Clock::time_point compute_start = Clock::now();
  const ErrorStatus input_status = validateFrameInput(input);
  if (!input_status.ok()) {
    return failure(input, input_status.code, input_status.message,
                   compute_start, timing_mode);
  }
  if (input.cloud->empty()) {
    return failure(input, ErrorCode::EmptyInput, "input point cloud is empty", compute_start,
                   timing_mode);
  }
  const ErrorStatus config_status = validateConfig(config);
  if (!config_status.ok()) {
    return failure(input, config_status.code, config_status.message,
                   compute_start, timing_mode);
  }

  FrameResult result;
  result.status = ErrorStatus::success();
  result.metadata = input.metadata;
  result.timing_mode = timing_mode;
  result.sac_seed = 12345;
  result.input_point_count = input.cloud->size();

  try {
    // 清理只改变进入 PCL 的计算集合，源点 ID 始终保留原始下标身份。
    const Clock::time_point cleanup_start = Clock::now();
    pcl::PointCloud<pcl::PointXYZI>::Ptr cleaned(
        new pcl::PointCloud<pcl::PointXYZI>);
    std::vector<std::uint64_t> cleaned_ids;
    cleaned->reserve(input.cloud->size());
    cleaned_ids.reserve(input.cloud->size());
    for (std::size_t index = 0; index < input.cloud->size(); ++index) {
      const pcl::PointXYZI& point = (*input.cloud)[index];
      if (isFinitePoint(point)) {
        cleaned->push_back(point);
        cleaned_ids.push_back(input.source_point_ids[index]);
      }
    }
    cleaned->width = static_cast<std::uint32_t>(cleaned->size());
    cleaned->height = 1;
    cleaned->is_dense = true;
    result.cleaned_point_count = cleaned->size();
    result.cleaned_source_point_ids = cleaned_ids;
    result.timings.finite_cleanup_ms =
        elapsedMilliseconds(cleanup_start, Clock::now());
    if (cleaned->empty()) {
      return failure(input, ErrorCode::EmptyAfterCleanup,
                     "no points remain after non-finite cleanup", compute_start, timing_mode);
    }

    const Clock::time_point roi_start = Clock::now();
    pcl::PointCloud<pcl::PointXYZI>::Ptr roi_cloud(
        new pcl::PointCloud<pcl::PointXYZI>);
    std::vector<std::uint64_t> roi_ids;
    roi_cloud->reserve(cleaned->size());
    roi_ids.reserve(cleaned->size());
    for (std::size_t index = 0; index < cleaned->size(); ++index) {
      if (inRoi((*cleaned)[index], config.roi)) {
        roi_cloud->push_back((*cleaned)[index]);
        roi_ids.push_back(cleaned_ids[index]);
      }
    }
    roi_cloud->width = static_cast<std::uint32_t>(roi_cloud->size());
    roi_cloud->height = 1;
    roi_cloud->is_dense = true;
    result.roi_point_count = roi_cloud->size();
    result.roi_source_point_ids = roi_ids;
    result.timings.roi_ms = elapsedMilliseconds(roi_start, Clock::now());
    if (roi_cloud->empty()) {
      return failure(input, ErrorCode::EmptyAfterRoi,
                     "no points remain after ROI cropping", compute_start, timing_mode);
    }

    const Clock::time_point voxel_start = Clock::now();
    pcl::VoxelGrid<pcl::PointXYZI> voxel_grid;
    voxel_grid.setInputCloud(roi_cloud);
    voxel_grid.setLeafSize(config.leaf_size, config.leaf_size,
                           config.leaf_size);
    voxel_grid.setSaveLeafLayout(true);
    pcl::PointCloud<pcl::PointXYZI>::Ptr voxels(
        new pcl::PointCloud<pcl::PointXYZI>);
    voxel_grid.filter(*voxels);
    const ProvenanceResult provenance = buildVoxelProvenance(
        *roi_cloud, roi_ids, voxel_grid, voxels->size());
    if (!provenance.status.ok()) {
      return failure(input, provenance.status.code, provenance.status.message,
                     compute_start, timing_mode);
    }
    result.voxel_provenance = provenance.voxels;
    result.voxel_point_count = voxels->size();
    result.timings.voxel_grid_ms =
        elapsedMilliseconds(voxel_start, Clock::now());

    std::vector<VoxelKey> key_by_centroid(voxels->size());
    for (const VoxelRecord& record : result.voxel_provenance) {
      key_by_centroid.at(record.centroid_index) = record.key;
    }

    const Clock::time_point sac_start = Clock::now();
    pcl::SACSegmentation<pcl::PointXYZI> segmentation(false);
    segmentation.setOptimizeCoefficients(true);
    segmentation.setModelType(pcl::SACMODEL_PLANE);
    segmentation.setMethodType(pcl::SAC_RANSAC);
    segmentation.setDistanceThreshold(config.sac_distance_threshold);
    segmentation.setMaxIterations(config.sac_max_iterations);
    segmentation.setInputCloud(voxels);
    pcl::PointIndices inliers;
    pcl::ModelCoefficients coefficients;
    segmentation.segment(inliers, coefficients);
    result.timings.sac_ms = elapsedMilliseconds(sac_start, Clock::now());
    if (inliers.indices.empty() || coefficients.values.size() != 4) {
      return failure(input, ErrorCode::SacFailure,
                     "PCL SAC did not find a valid plane or ground inliers", compute_start,
                     timing_mode);
    }
    for (std::size_t index = 0; index < 4; ++index) {
      result.plane_coefficients[index] = coefficients.values[index];
    }
    normalizePlane(result.plane_coefficients);

    const Clock::time_point removal_start = Clock::now();
    std::vector<bool> is_ground(voxels->size(), false);
    for (int index : inliers.indices) {
      if (index < 0 || static_cast<std::size_t>(index) >= voxels->size()) {
        return failure(input, ErrorCode::SacFailure,
                       "PCL SAC returned an out-of-range inlier index", compute_start, timing_mode);
      }
      is_ground[static_cast<std::size_t>(index)] = true;
    }
    pcl::PointCloud<pcl::PointXYZI>::Ptr obstacles(
        new pcl::PointCloud<pcl::PointXYZI>);
    std::vector<std::size_t> obstacle_to_centroid;
    result.ground_mask.reserve(voxels->size());
    for (std::size_t index = 0; index < voxels->size(); ++index) {
      result.ground_mask.push_back({key_by_centroid[index], is_ground[index]});
      if (is_ground[index]) {
        ++result.ground_point_count;
      } else {
        obstacles->push_back((*voxels)[index]);
        obstacle_to_centroid.push_back(index);
      }
    }
    obstacles->width = static_cast<std::uint32_t>(obstacles->size());
    obstacles->height = 1;
    obstacles->is_dense = true;
    result.obstacle_point_count = obstacles->size();
    result.timings.ground_removal_ms =
        elapsedMilliseconds(removal_start, Clock::now());

    const Clock::time_point cluster_start = Clock::now();
    if (!obstacles->empty()) {
      pcl::search::KdTree<pcl::PointXYZI>::Ptr tree(
          new pcl::search::KdTree<pcl::PointXYZI>);
      tree->setInputCloud(obstacles);
      pcl::EuclideanClusterExtraction<pcl::PointXYZI> extraction;
      extraction.setClusterTolerance(config.cluster_tolerance);
      extraction.setMinClusterSize(
          static_cast<pcl::uindex_t>(config.cluster_min_size));
      extraction.setMaxClusterSize(
          static_cast<pcl::uindex_t>(config.cluster_max_size));
      extraction.setSearchMethod(tree);
      extraction.setInputCloud(obstacles);
      std::vector<pcl::PointIndices> cluster_indices;
      extraction.extract(cluster_indices);
      result.clusters.reserve(cluster_indices.size());
      for (const pcl::PointIndices& indices : cluster_indices) {
        ClusterResult cluster;
        Eigen::Vector4f centroid = Eigen::Vector4f::Zero();
        for (int obstacle_index : indices.indices) {
          if (obstacle_index < 0 ||
              static_cast<std::size_t>(obstacle_index) >= obstacles->size()) {
            return failure(input, ErrorCode::ClusteringFailure,
                           "PCL clustering returned an out-of-range member index", compute_start,
                           timing_mode);
          }
          const std::size_t original =
              obstacle_to_centroid[static_cast<std::size_t>(obstacle_index)];
          cluster.members.push_back(key_by_centroid[original]);
          centroid += (*obstacles)[static_cast<std::size_t>(obstacle_index)]
                          .getVector4fMap();
        }
        if (!indices.indices.empty()) {
          centroid /= static_cast<float>(indices.indices.size());
        }
        cluster.centroid = {centroid.x(), centroid.y(), centroid.z()};
        result.clusters.push_back(std::move(cluster));
      }
    }
    result.timings.clustering_ms =
        elapsedMilliseconds(cluster_start, Clock::now());

    const Clock::time_point normalization_start = Clock::now();
    sortCanonicalResult(result);
    result.timings.normalization_ms =
        elapsedMilliseconds(normalization_start, Clock::now());
    result.timings.compute_only_ms =
        elapsedMilliseconds(compute_start, Clock::now());
    return result;
  } catch (const std::exception& error) {
    return failure(input, ErrorCode::ClusteringFailure,
                   std::string("PCL pipeline exception: ") + error.what(),
                   compute_start, timing_mode);
  }
}

}  // namespace lidar_ground_cluster
