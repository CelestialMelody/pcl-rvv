// ScanOdometry 正式 pipeline 的公共 app-local 类型。
//
// 第一版只支持 PointXYZ、float、dense xyz AoS 和至少 16 条对应关系。这里不定义
// shared harness ABI；Phase 5 的 runtime adapter 只负责把这些结果转换为共享 dataclass。

#ifndef SCAN_ODOMETRY_TYPES_H
#define SCAN_ODOMETRY_TYPES_H

#include <pcl/point_cloud.h>
#include <pcl/point_types.h>

#include <Eigen/Core>

#include <cstddef>
#include <optional>
#include <string>

namespace scan_odometry {

using Point = pcl::PointXYZ;
using Cloud = pcl::PointCloud<Point>;

enum class Mode { Provided, PclIcp };

enum class ResultStatus {
  Estimated,
  InvalidInput,
  InsufficientCorrespondences,
  Degenerate,
  MaxIterationsReached,
};

struct CorrespondenceRow {
  int query_index = -1;
  int match_index = -1;
  double squared_distance = 0.0;
};

struct ProvidedOptions {
  std::size_t min_correspondences = 16;
  double distance_tolerance_m2 = 1e-5;
  double degeneracy_absolute_eigenvalue_m2 = 1e-12;
  double degeneracy_relative_eigenvalue = 1e-6;
  double residual_max_m2 = 1e-6;
};

struct IcpOptions {
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW

  Eigen::Matrix4f initial_pose = Eigen::Matrix4f::Identity();
  double max_correspondence_distance_m = 3.0;
  std::size_t max_iterations = 30;
  double transformation_epsilon_m2 = 1e-8;
  double rotation_epsilon_cos = 0.999999;
  double relative_fitness_epsilon = 1e-6;
  std::size_t required_consecutive_stable_iterations = 1;
  std::size_t min_correspondences = 16;
  double degeneracy_absolute_eigenvalue_m2 = 1e-12;
  double degeneracy_relative_eigenvalue = 1e-6;
  double residual_max_m2 = 1e-4;
};

struct ConvergenceResult {
  bool valid = false;
  bool translation_stable = false;
  bool rotation_stable = false;
  bool transform_stable = false;
  bool fitness_stable = false;
  bool stable = false;
};

// 组件计时（component timing）：pipeline 直接累加的原始区间。
//
// 这些值不是对外的 stage 合同；Phase 4 的 `OutputTiming` 会按冻结归属把它们聚合成互斥 stage
// （`covariance_rank_ms` 归入 `validate_prepare_ms`，`residual_calculation_ms` 与
// `convergence_check_ms` 归入 `residual_quality_ms`），避免同一区间被重复计时。
struct PipelineTiming {
  double io_ms = 0.0;
  double load_decode_ms = 0.0;
  double validate_prepare_ms = 0.0;
  double correspondence_build_ms = 0.0;
  double covariance_rank_ms = 0.0;
  double rigid_svd_ms = 0.0;
  double source_transform_ms = 0.0;
  double residual_calculation_ms = 0.0;
  double convergence_check_ms = 0.0;
  double pcl_call_ms = 0.0;
  double registration_total_ms = 0.0;
  double full_e2e_ms = 0.0;
};

struct PipelineResult {
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW

  Mode mode = Mode::Provided;
  ResultStatus status = ResultStatus::InvalidInput;
  std::string error_code = "invalid_input";
  bool eligible = false;
  // `call_attempted` is intentionally restricted to the rigid SVD public call.
  // Search has its own flag so both modes preserve the same meaning.
  bool search_call_attempted = false;
  bool call_attempted = false;
  bool converged = false;
  bool has_estimated_pose = false;
  Eigen::Matrix4f estimated_pose = Eigen::Matrix4f::Identity();
  std::size_t correspondence_count = 0;
  std::size_t iteration_count = 0;
  std::size_t source_transform_call_count = 0;
  // 当前轮应用 T_delta 之后的残差均值；这是唯一的收敛 fitness 输入。
  double mean_squared_residual_m2 = 0.0;
  // 当前轮搜索返回的对应关系距离均值（应用 T_delta 之前）。只作诊断，不参与收敛门禁。
  double last_search_mean_squared_distance_m2 = 0.0;
  PipelineTiming timing;
};

// 互斥 stage 计时（Phase 4 冻结的对外 stage 合同）。
//
// 每个 wall-clock 区间只属于一个 stage；`orchestration_ms` 是使分解闭合的余项。该视图与
// `AttributionTiming` 描述同一段时间的两种切分，严禁相加。
struct StageTiming {
  double io_ms = 0.0;
  double load_decode_ms = 0.0;
  double validate_prepare_ms = 0.0;
  double correspondence_build_ms = 0.0;
  double rigid_svd_ms = 0.0;
  double source_transform_ms = 0.0;
  double residual_quality_ms = 0.0;
  double orchestration_ms = 0.0;
  double full_e2e_ms = 0.0;
};

// PCL/app 归因视图：同一段 full E2E 按 PCL public call 与 app bookkeeping 二分。
struct AttributionTiming {
  double io_ms = 0.0;
  double pcl_call_ms = 0.0;
  double app_bookkeeping_ms = 0.0;
  double full_e2e_ms = 0.0;
};

// 规范 frame-pair 身份；Phase 4 输出把它与结果绑定，不依赖自由文本。
struct FrameIdentity {
  std::string dataset_id;
  std::string frame_pair_id;
  std::size_t sequence_index = 0;
  std::string source_frame_id;
  std::string target_frame_id;
  std::string source_cloud_sha256;
  std::string target_cloud_sha256;
  std::optional<std::string> correspondence_sha256;
  std::string source_sha256;
  std::string target_sha256;
};

// 可选真值误差；无真值时必须保持 JSON null 语义，而不是填 0。
struct TruthError {
  bool present = false;
  double rotation_error_rad = 0.0;
  double translation_error_m = 0.0;
};

// 一条正式 JSONL 记录：把 frame 身份、pipeline 结果、真值误差和两种计时视图绑定在一起。
//
// `stage` 与 `attribution` 是对同一次 `full_e2e_ms` 的两种切分，消费方严禁相加。本结构不含
// `serialization_ms` 或 `outer_wall_clock_ms`；完整进程成本由正式 board execution record 提供。
struct OutputRecord {
  EIGEN_MAKE_ALIGNED_OPERATOR_NEW

  FrameIdentity identity;
  PipelineResult result;
  TruthError truth_error;
  StageTiming stage;
  AttributionTiming attribution;
};

const char* resultStatusName(ResultStatus status);
const char* modeName(Mode mode);

}  // namespace scan_odometry

#endif  // SCAN_ODOMETRY_TYPES_H
