// provided 模式的 app-local pipeline：输入门禁 -> correspondence 校验 -> covariance
// 有效秩 -> PCL SVD correspondence overload -> 刚体与残差校验。

#include "scan_odometry/pipeline.h"

#include "scan_odometry/correspondence.h"

#include <pcl/common/transforms.h>
#include <pcl/registration/correspondence_estimation.h>
#include <pcl/registration/transformation_estimation_svd.h>

#include <Eigen/Eigenvalues>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <memory>
#include <optional>
#include <stdexcept>

namespace scan_odometry {
namespace {

using Clock = std::chrono::steady_clock;

double elapsedMilliseconds(Clock::time_point start)
{
  return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

bool cloudIsFinite(const Cloud& cloud)
{
  if (cloud.empty() || !cloud.is_dense)
    return false;
  for (const Point& point : cloud) {
    if (!std::isfinite(point.x) || !std::isfinite(point.y) ||
        !std::isfinite(point.z)) {
      return false;
    }
  }
  return true;
}

int covarianceRank(const Cloud& cloud,
                   const pcl::Correspondences& correspondences,
                   bool use_query,
                   double absolute_eigenvalue_m2,
                   double relative_eigenvalue)
{
  Eigen::Vector3d mean = Eigen::Vector3d::Zero();
  for (const pcl::Correspondence& correspondence : correspondences) {
    const int index = use_query ? correspondence.index_query : correspondence.index_match;
    mean += cloud[static_cast<std::size_t>(index)].getVector3fMap().cast<double>();
  }
  mean /= static_cast<double>(correspondences.size());

  Eigen::Matrix3d covariance = Eigen::Matrix3d::Zero();
  for (const pcl::Correspondence& correspondence : correspondences) {
    const int index = use_query ? correspondence.index_query : correspondence.index_match;
    const Eigen::Vector3d centered =
        cloud[static_cast<std::size_t>(index)].getVector3fMap().cast<double>() - mean;
    covariance.noalias() += centered * centered.transpose();
  }
  covariance /= static_cast<double>(correspondences.size());
  const Eigen::SelfAdjointEigenSolver<Eigen::Matrix3d> solver(covariance);
  if (solver.info() != Eigen::Success)
    return 0;
  const Eigen::Vector3d eigenvalues = solver.eigenvalues().cwiseMax(0.0);
  const double maximum = eigenvalues.maxCoeff();
  if (!std::isfinite(maximum) || maximum <= absolute_eigenvalue_m2)
    return 0;
  int rank = 0;
  for (const double eigenvalue : eigenvalues) {
    if (eigenvalue / maximum > relative_eigenvalue)
      ++rank;
  }
  return rank;
}

bool rigidTransformIsValid(const Eigen::Matrix4f& transform)
{
  if (!transform.allFinite())
    return false;
  if ((transform.row(3) - Eigen::RowVector4f(0.0f, 0.0f, 0.0f, 1.0f)).norm() > 1e-6f)
    return false;
  const Eigen::Matrix3f rotation = transform.block<3, 3>(0, 0);
  return (rotation.transpose() * rotation - Eigen::Matrix3f::Identity()).norm() <= 1e-4f &&
         std::abs(rotation.determinant() - 1.0f) <= 1e-4f;
}

double meanSearchSquaredDistance(const pcl::Correspondences& correspondences)
{
  double sum = 0.0;
  for (const pcl::Correspondence& correspondence : correspondences)
    sum += static_cast<double>(correspondence.distance);
  return sum / static_cast<double>(correspondences.size());
}

double meanResidualSquaredDistance(const Cloud& source_current,
                                   const Cloud& target,
                                   const pcl::Correspondences& correspondences)
{
  double sum = 0.0;
  for (const pcl::Correspondence& correspondence : correspondences) {
    const Eigen::Vector3f delta =
        source_current[static_cast<std::size_t>(correspondence.index_query)]
            .getVector3fMap() -
        target[static_cast<std::size_t>(correspondence.index_match)].getVector3fMap();
    sum += static_cast<double>(delta.squaredNorm());
  }
  return sum / static_cast<double>(correspondences.size());
}

void updateRegistrationTotal(PipelineResult& result)
{
  result.timing.registration_total_ms =
      result.timing.correspondence_build_ms + result.timing.rigid_svd_ms;
}

// PCL public call 的嵌套区间累加到 `pcl_call_ms`，用于 Phase 4 的归因视图。
// 该区间与互斥 stage 是对同一段时间的两种切分，严禁相加。
void addPclCallMs(PipelineResult& result, double milliseconds)
{
  result.timing.pcl_call_ms += milliseconds;
}

bool icpOptionsAreValid(const IcpOptions& options)
{
  return rigidTransformIsValid(options.initial_pose) &&
         std::isfinite(options.max_correspondence_distance_m) &&
         options.max_correspondence_distance_m > 0.0 &&
         options.max_iterations >= 1 &&
         std::isfinite(options.transformation_epsilon_m2) &&
         options.transformation_epsilon_m2 >= 0.0 &&
         std::isfinite(options.rotation_epsilon_cos) &&
         options.rotation_epsilon_cos >= -1.0 &&
         options.rotation_epsilon_cos <= 1.0 &&
         std::isfinite(options.relative_fitness_epsilon) &&
         options.relative_fitness_epsilon >= 0.0 &&
         options.relative_fitness_epsilon < 1.0 &&
         options.required_consecutive_stable_iterations == 1 &&
         options.min_correspondences >= 16 &&
         std::isfinite(options.degeneracy_absolute_eigenvalue_m2) &&
         options.degeneracy_absolute_eigenvalue_m2 >= 0.0 &&
         std::isfinite(options.degeneracy_relative_eigenvalue) &&
         options.degeneracy_relative_eigenvalue > 0.0 &&
         options.degeneracy_relative_eigenvalue <= 1.0 &&
         std::isfinite(options.residual_max_m2) && options.residual_max_m2 >= 0.0;
}

}  // namespace

const char* resultStatusName(ResultStatus status)
{
  switch (status) {
    case ResultStatus::Estimated:
      return "estimated";
    case ResultStatus::InvalidInput:
      return "invalid_input";
    case ResultStatus::InsufficientCorrespondences:
      return "insufficient_correspondences";
    case ResultStatus::Degenerate:
      return "degenerate";
    case ResultStatus::MaxIterationsReached:
      return "max_iterations_reached";
  }
  return "invalid_input";
}

const char* modeName(Mode mode)
{
  switch (mode) {
    case Mode::Provided:
      return "provided";
    case Mode::PclIcp:
      return "pcl_icp";
  }
  return "provided";
}

Mode parseMode(const std::string& value)
{
  if (value == "provided")
    return Mode::Provided;
  if (value == "pcl_icp")
    return Mode::PclIcp;
  throw std::invalid_argument("unknown scan_odometry mode: " + value);
}

PipelineResult runProvided(const Cloud& source,
                           const Cloud& target,
                           const std::vector<CorrespondenceRow>& rows,
                           const ProvidedOptions& options)
{
  PipelineResult result;
  result.mode = Mode::Provided;
  if (!cloudIsFinite(source) || !cloudIsFinite(target)) {
    result.error_code = "invalid_cloud";
    return result;
  }
  if (!std::isfinite(options.degeneracy_absolute_eigenvalue_m2) ||
      options.degeneracy_absolute_eigenvalue_m2 < 0.0 ||
      !std::isfinite(options.degeneracy_relative_eigenvalue) ||
      options.degeneracy_relative_eigenvalue <= 0.0 ||
      options.degeneracy_relative_eigenvalue > 1.0 ||
      !std::isfinite(options.residual_max_m2) || options.residual_max_m2 < 0.0) {
    result.error_code = "invalid_provided_options";
    return result;
  }

  // provided 的 A：TSV row 校验与 PCL correspondences 构造。该区间不是 0，也不含 SVD 与 transform。
  const auto correspondence_start = Clock::now();
  const CorrespondenceBuildResult built =
      buildProvidedCorrespondences(source, target, rows, options);
  result.timing.correspondence_build_ms += elapsedMilliseconds(correspondence_start);
  updateRegistrationTotal(result);
  if (built.status != ResultStatus::Estimated) {
    result.status = built.status;
    result.error_code = built.error_code;
    return result;
  }
  result.eligible = true;
  result.correspondence_count = built.correspondences.size();
  const auto covariance_start = Clock::now();
  const int source_rank = covarianceRank(source,
                                         built.correspondences,
                                         true,
                                         options.degeneracy_absolute_eigenvalue_m2,
                                         options.degeneracy_relative_eigenvalue);
  const int target_rank = covarianceRank(target,
                                         built.correspondences,
                                         false,
                                         options.degeneracy_absolute_eigenvalue_m2,
                                         options.degeneracy_relative_eigenvalue);
  result.timing.covariance_rank_ms += elapsedMilliseconds(covariance_start);
  if (source_rank < 2 || target_rank < 2) {
    result.status = ResultStatus::Degenerate;
    result.error_code = "covariance_rank_below_two";
    return result;
  }

  pcl::registration::TransformationEstimationSVD<Point, Point, float> estimator;
  result.call_attempted = true;
  const auto svd_start = Clock::now();
  estimator.estimateRigidTransformation(
      source, target, built.correspondences, result.estimated_pose);
  const double svd_ms = elapsedMilliseconds(svd_start);
  result.timing.rigid_svd_ms += svd_ms;
  addPclCallMs(result, svd_ms);
  updateRegistrationTotal(result);
  if (!rigidTransformIsValid(result.estimated_pose)) {
    result.error_code = "invalid_estimated_pose";
    return result;
  }

  Cloud aligned;
  const auto transform_start = Clock::now();
  pcl::transformPointCloud(source, aligned, result.estimated_pose);
  const double transform_ms = elapsedMilliseconds(transform_start);
  result.timing.source_transform_ms += transform_ms;
  addPclCallMs(result, transform_ms);
  ++result.source_transform_call_count;
  double squared_sum = 0.0;
  for (const pcl::Correspondence& correspondence : built.correspondences) {
    const Eigen::Vector3f delta =
        aligned[static_cast<std::size_t>(correspondence.index_query)].getVector3fMap() -
        target[static_cast<std::size_t>(correspondence.index_match)].getVector3fMap();
    squared_sum += static_cast<double>(delta.squaredNorm());
  }
  result.mean_squared_residual_m2 = squared_sum / built.correspondences.size();
  if (!std::isfinite(result.mean_squared_residual_m2) ||
      result.mean_squared_residual_m2 > options.residual_max_m2) {
    result.error_code = "residual_quality_failed";
    return result;
  }

  result.status = ResultStatus::Estimated;
  result.error_code = "none";
  result.has_estimated_pose = true;
  return result;
}

ConvergenceResult evaluateIcpConvergence(
    const Eigen::Matrix4f& delta,
    double current_mean_squared_residual_m2,
    std::optional<double> previous_mean_squared_residual_m2,
    const IcpOptions& options)
{
  ConvergenceResult result;
  if (!rigidTransformIsValid(delta) ||
      !std::isfinite(current_mean_squared_residual_m2) ||
      current_mean_squared_residual_m2 < 0.0 ||
      (previous_mean_squared_residual_m2.has_value() &&
       (!std::isfinite(*previous_mean_squared_residual_m2) ||
        *previous_mean_squared_residual_m2 < 0.0))) {
    return result;
  }

  result.valid = true;
  result.translation_stable =
      static_cast<double>(delta.block<3, 1>(0, 3).squaredNorm()) <=
      options.transformation_epsilon_m2;
  const double rotation_cosine = std::clamp(
      (static_cast<double>(delta.block<3, 3>(0, 0).trace()) - 1.0) / 2.0,
      -1.0,
      1.0);
  result.rotation_stable = rotation_cosine >= options.rotation_epsilon_cos;
  result.transform_stable = result.translation_stable && result.rotation_stable;

  if (previous_mean_squared_residual_m2.has_value()) {
    const double previous = *previous_mean_squared_residual_m2;
    if (previous == 0.0) {
      result.fitness_stable = current_mean_squared_residual_m2 == 0.0;
    }
    else {
      result.fitness_stable =
          std::abs(current_mean_squared_residual_m2 - previous) / previous <=
          options.relative_fitness_epsilon;
    }
  }
  result.stable = result.transform_stable || result.fitness_stable;
  return result;
}

PipelineResult runPclIcp(const Cloud& source,
                         const Cloud& target,
                         const IcpOptions& options)
{
  PipelineResult result;
  result.mode = Mode::PclIcp;
  if (!cloudIsFinite(source) || !cloudIsFinite(target)) {
    result.error_code = "invalid_cloud";
    return result;
  }
  if (!icpOptionsAreValid(options)) {
    result.error_code = "invalid_icp_options";
    return result;
  }
  result.eligible = true;

  Cloud::Ptr source_current(new Cloud);
  const auto initial_transform_start = Clock::now();
  pcl::transformPointCloud(source, *source_current, options.initial_pose);
  const double initial_transform_ms = elapsedMilliseconds(initial_transform_start);
  result.timing.source_transform_ms += initial_transform_ms;
  addPclCallMs(result, initial_transform_ms);
  ++result.source_transform_call_count;
  if (!cloudIsFinite(*source_current)) {
    result.error_code = "invalid_initial_transform";
    return result;
  }

  const Cloud::ConstPtr target_ptr(new Cloud(target));
  pcl::registration::CorrespondenceEstimation<Point, Point, float>
      correspondence_estimator;
  correspondence_estimator.setInputTarget(target_ptr);
  pcl::registration::TransformationEstimationSVD<Point, Point, float>
      transformation_estimator;

  Eigen::Matrix4f current_pose = options.initial_pose;
  std::optional<double> previous_mean_squared_residual_m2;
  for (std::size_t iteration = 0; iteration < options.max_iterations;
       ++iteration) {
    const auto correspondence_start = Clock::now();
    correspondence_estimator.setInputSource(source_current);
    pcl::Correspondences raw_correspondences;
    result.search_call_attempted = true;
    const auto search_call_start = Clock::now();
    correspondence_estimator.determineCorrespondences(
        raw_correspondences, options.max_correspondence_distance_m);
    addPclCallMs(result, elapsedMilliseconds(search_call_start));
    const CorrespondenceBuildResult built = validateSearchCorrespondences(
        *source_current,
        target,
        raw_correspondences,
        options.min_correspondences,
        options.max_correspondence_distance_m);
    result.timing.correspondence_build_ms +=
        elapsedMilliseconds(correspondence_start);
    updateRegistrationTotal(result);
    if (built.status != ResultStatus::Estimated) {
      result.status = built.status;
      result.error_code = built.error_code;
      return result;
    }

    result.correspondence_count = built.correspondences.size();
    result.last_search_mean_squared_distance_m2 =
        meanSearchSquaredDistance(built.correspondences);
    if (!std::isfinite(result.last_search_mean_squared_distance_m2)) {
      result.error_code = "non_finite_mse";
      return result;
    }
    const auto covariance_start = Clock::now();
    const int source_rank = covarianceRank(
        *source_current,
        built.correspondences,
        true,
        options.degeneracy_absolute_eigenvalue_m2,
        options.degeneracy_relative_eigenvalue);
    const int target_rank = covarianceRank(
        target,
        built.correspondences,
        false,
        options.degeneracy_absolute_eigenvalue_m2,
        options.degeneracy_relative_eigenvalue);
    result.timing.covariance_rank_ms +=
        elapsedMilliseconds(covariance_start);
    if (source_rank < 2 || target_rank < 2) {
      result.status = ResultStatus::Degenerate;
      result.error_code = "covariance_rank_below_two";
      return result;
    }

    Eigen::Matrix4f delta = Eigen::Matrix4f::Identity();
    const auto svd_start = Clock::now();
    result.call_attempted = true;
    transformation_estimator.estimateRigidTransformation(
        *source_current, target, built.correspondences, delta);
    const double svd_ms = elapsedMilliseconds(svd_start);
    result.timing.rigid_svd_ms += svd_ms;
    addPclCallMs(result, svd_ms);
    updateRegistrationTotal(result);
    if (!rigidTransformIsValid(delta)) {
      result.error_code = "invalid_incremental_pose";
      return result;
    }

    const auto transform_start = Clock::now();
    pcl::transformPointCloud(*source_current, *source_current, delta);
    const double transform_ms = elapsedMilliseconds(transform_start);
    result.timing.source_transform_ms += transform_ms;
    addPclCallMs(result, transform_ms);
    ++result.source_transform_call_count;
    ++result.iteration_count;
    current_pose = delta * current_pose;
    if (!rigidTransformIsValid(current_pose) || !cloudIsFinite(*source_current)) {
      result.error_code = "invalid_accumulated_pose";
      return result;
    }

    const auto residual_start = Clock::now();
    result.mean_squared_residual_m2 = meanResidualSquaredDistance(
        *source_current, target, built.correspondences);
    result.timing.residual_calculation_ms +=
        elapsedMilliseconds(residual_start);
    // 收敛门禁必须使用本轮应用 T_delta 之后的 residual；`last_search_mean_squared_distance_m2`
    // 是搜索前的对应关系距离，只作为诊断字段保留。
    const auto convergence_start = Clock::now();
    const ConvergenceResult convergence = evaluateIcpConvergence(
        delta,
        result.mean_squared_residual_m2,
        previous_mean_squared_residual_m2,
        options);
    result.timing.convergence_check_ms +=
        elapsedMilliseconds(convergence_start);
    if (!convergence.valid ||
        !std::isfinite(result.mean_squared_residual_m2)) {
      result.error_code = "non_finite_mse";
      return result;
    }
    if (convergence.stable) {
      if (result.mean_squared_residual_m2 > options.residual_max_m2) {
        result.error_code = "residual_quality_failed";
        return result;
      }
      result.status = ResultStatus::Estimated;
      result.error_code = "none";
      result.converged = true;
      result.has_estimated_pose = true;
      result.estimated_pose = current_pose;
      return result;
    }
    previous_mean_squared_residual_m2 =
        result.mean_squared_residual_m2;
  }

  result.status = ResultStatus::MaxIterationsReached;
  result.error_code = "max_iterations_reached";
  result.converged = false;
  result.has_estimated_pose = false;
  return result;
}

}  // namespace scan_odometry
