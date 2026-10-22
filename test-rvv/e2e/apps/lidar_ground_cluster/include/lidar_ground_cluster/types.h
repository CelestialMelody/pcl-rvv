#pragma once

// C++ 合同类型只在本文件定义。adapter、流水线、序列化和质量评估只引用
// 这些类型，避免同一字段在多个边界产生不兼容副本。

#include <pcl/point_cloud.h>
#include <pcl/point_types.h>

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace lidar_ground_cluster {

enum class TruthAvailability { Required, Optional, Partial, Absent };
enum class SemanticLabel : std::uint8_t { Ground, Obstacle, Ignore };
enum class SacSeedPolicy { PclFixed12345 };
enum class SacModel { Plane };
enum class SacMethod { Ransac };
enum class TimingMode { Correctness, Performance };
enum class ResultState { Success, Error };

enum class ErrorCode {
  None,
  InvalidArgument,
  IoError,
  PcdContractViolation,
  TruthContractViolation,
  FrameIdentityMismatch,
  SourceHashMismatch,
  FrameContractViolation,
  EmptyInput,
  EmptyAfterCleanup,
  EmptyAfterRoi,
  VoxelMappingFailure,
  SacFailure,
  ClusteringFailure,
  TruthEvaluationFailure,
  SerializationFailure,
};

struct ErrorStatus {
  ResultState state{ResultState::Success};
  ErrorCode code{ErrorCode::None};
  std::string message;

  static ErrorStatus success() { return {}; }
  static ErrorStatus error(ErrorCode value, std::string detail) {
    return {ResultState::Error, value, std::move(detail)};
  }
  bool ok() const { return state == ResultState::Success; }
};

struct TruthCapability {
  TruthAvailability semantic{TruthAvailability::Absent};
  TruthAvailability instance{TruthAvailability::Absent};
};

struct FrameMetadata {
  std::string dataset_id;
  std::string frame_id;
  std::string source_sha256;
};

struct FrameInput {
  pcl::PointCloud<pcl::PointXYZI>::Ptr cloud{
      new pcl::PointCloud<pcl::PointXYZI>};
  std::vector<std::uint64_t> source_point_ids;
  std::optional<std::vector<SemanticLabel>> semantic_labels;
  std::optional<std::vector<std::uint32_t>> instance_ids;
  TruthCapability truth;
  FrameMetadata metadata;
};

inline bool isFinitePoint(const pcl::PointXYZI& point) {
  return std::isfinite(point.x) && std::isfinite(point.y) &&
         std::isfinite(point.z) && std::isfinite(point.intensity);
}

struct FrameSpec {
  std::filesystem::path point_cloud_path;
  std::filesystem::path truth_path;
  FrameMetadata metadata;
  TruthCapability truth;
  // 外部数据集可提供两个文件摘要；保留为空时兼容 synthetic 的组合摘要合同。
  std::string point_cloud_sha256;
  std::string truth_sha256;
  // adapter 配置由 runner 从 resolved dataset 显式展开，C++ 不读取环境变量/YAML。
  std::string adapter{"synthetic_pcd"};
  std::filesystem::path data_root;
  std::vector<std::uint16_t> ground_labels;
  std::vector<std::uint16_t> obstacle_labels;
  std::vector<std::uint16_t> ignore_labels;
};

struct RoiConfig {
  float min_x{-20.0F};
  float max_x{20.0F};
  float min_y{-20.0F};
  float max_y{20.0F};
  float min_z{-3.0F};
  float max_z{8.0F};
};

struct PipelineConfig {
  RoiConfig roi;
  float leaf_size{0.2F};
  SacModel sac_model{SacModel::Plane};
  SacMethod sac_method{SacMethod::Ransac};
  double sac_distance_threshold{0.15};
  int sac_max_iterations{100};
  SacSeedPolicy sac_seed_policy{SacSeedPolicy::PclFixed12345};
  double cluster_tolerance{0.5};
  std::size_t cluster_min_size{3};
  std::size_t cluster_max_size{10000};
};

struct VoxelKey {
  int x{};
  int y{};
  int z{};

  friend bool operator==(const VoxelKey& lhs, const VoxelKey& rhs) {
    return lhs.x == rhs.x && lhs.y == rhs.y && lhs.z == rhs.z;
  }
  friend bool operator<(const VoxelKey& lhs, const VoxelKey& rhs) {
    if (lhs.x != rhs.x) return lhs.x < rhs.x;
    if (lhs.y != rhs.y) return lhs.y < rhs.y;
    return lhs.z < rhs.z;
  }
};

struct VoxelRecord {
  VoxelKey key;
  std::size_t centroid_index{};
  std::vector<std::uint64_t> contributors;

  friend bool operator==(const VoxelRecord& lhs, const VoxelRecord& rhs) {
    return lhs.key == rhs.key && lhs.centroid_index == rhs.centroid_index &&
           lhs.contributors == rhs.contributors;
  }
};

struct GroundMaskRecord {
  VoxelKey key;
  bool ground{};

  friend bool operator==(const GroundMaskRecord& lhs,
                         const GroundMaskRecord& rhs) {
    return lhs.key == rhs.key && lhs.ground == rhs.ground;
  }
};

struct ClusterResult {
  std::vector<VoxelKey> members;
  std::array<double, 3> centroid{};

  friend bool operator==(const ClusterResult& lhs, const ClusterResult& rhs) {
    return lhs.members == rhs.members && lhs.centroid == rhs.centroid;
  }
};

enum class MetricStatus { Available, NotAvailable, Failed };
enum class QualityStatus { Passed, NotAvailable, Failed };

struct BinaryClassMetrics {
  std::size_t true_positive{};
  std::size_t false_positive{};
  std::size_t false_negative{};
  std::optional<double> precision;
  std::optional<double> recall;
  std::optional<double> f1;
};

struct SemanticQuality {
  TruthAvailability capability{TruthAvailability::Absent};
  MetricStatus status{MetricStatus::NotAvailable};
  bool truth_present{};
  std::size_t labeled_numerator{};
  std::size_t eligible_denominator{};
  std::optional<double> coverage;
  BinaryClassMetrics ground;
  BinaryClassMetrics obstacle;
};

struct InstanceQuality {
  TruthAvailability capability{TruthAvailability::Absent};
  MetricStatus status{MetricStatus::NotAvailable};
  bool truth_present{};
  std::size_t labeled_numerator{};
  std::size_t eligible_denominator{};
  std::optional<double> coverage;
  std::size_t truth_instance_count{};
  std::size_t predicted_instance_count{};
  std::size_t matched_instance_count{};
  std::optional<double> matching_rate;
  std::size_t false_merges{};
  std::size_t false_splits{};
  std::optional<double> matched_centroid_error_m;
  std::optional<double> matched_size_error_points;
};

struct VoxelTruthRecord {
  VoxelKey key;
  std::optional<SemanticLabel> semantic;
  std::optional<std::vector<std::uint32_t>> instance_ids;
};

struct QualityReport {
  QualityStatus status{QualityStatus::NotAvailable};
  bool required_failure{};
  SemanticQuality semantic;
  InstanceQuality instance;
  std::vector<VoxelTruthRecord> voxel_truth;
  std::vector<std::string> errors;
};

struct StageTimings {
  double finite_cleanup_ms{};
  double roi_ms{};
  double voxel_grid_ms{};
  double sac_ms{};
  double ground_removal_ms{};
  double clustering_ms{};
  double normalization_ms{};
  double compute_only_ms{};
};

struct FrameResult {
  ErrorStatus status;
  FrameMetadata metadata;
  TimingMode timing_mode{TimingMode::Correctness};
  std::uint32_t sac_seed{12345};
  std::size_t input_point_count{};
  std::size_t cleaned_point_count{};
  std::size_t roi_point_count{};
  std::size_t voxel_point_count{};
  std::size_t ground_point_count{};
  std::size_t obstacle_point_count{};
  std::vector<std::uint64_t> cleaned_source_point_ids;
  std::vector<std::uint64_t> roi_source_point_ids;
  std::vector<VoxelRecord> voxel_provenance;
  std::array<double, 4> plane_coefficients{};
  std::vector<GroundMaskRecord> ground_mask;
  std::vector<ClusterResult> clusters;
  QualityReport quality;
  StageTimings timings;
};

}  // namespace lidar_ground_cluster
