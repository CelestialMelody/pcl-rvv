// ScanOdometry Phase 3 pcl_icp 合同测试。
//
// 测试直接调用 app-local pipeline，覆盖 PCL CorrespondenceEstimation 单向最近邻、
// 增量 SVD、source_current 原地更新、左乘累计和自有收敛算法。QEMU 运行只构成
// developer-preview correctness（开发预览正确性），不构成正式路径或性能证据。

#include "scan_odometry/pipeline.h"

#include <pcl/common/transforms.h>

#include <gtest/gtest.h>

#include <cmath>
#include <cstdint>
#include <limits>
#include <optional>

namespace {

using scan_odometry::Cloud;
using scan_odometry::IcpOptions;
using scan_odometry::Mode;
using scan_odometry::PipelineResult;
using scan_odometry::Point;
using scan_odometry::ResultStatus;

struct Lcg {
  std::uint64_t state;
  explicit Lcg(std::uint64_t seed) : state(seed) {}
  double nextUnit() {
    state = state * 6364136223846793005ULL + 1442695040888963407ULL;
    return static_cast<double>((state >> 11) & ((1ULL << 53) - 1)) /
           double(1ULL << 53);
  }
  double nextRange(double lo, double hi) { return lo + (hi - lo) * nextUnit(); }
};

Cloud makeCloud(int count, std::uint64_t seed) {
  Lcg rng(seed);
  Cloud cloud;
  cloud.reserve(count);
  for (int index = 0; index < count; ++index) {
    cloud.push_back(Point(float(rng.nextRange(-3.0, 3.0)),
                          float(rng.nextRange(-3.0, 3.0)),
                          float(rng.nextRange(-1.0, 1.0))));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makeSeparatedCloud(int count) {
  Cloud cloud;
  cloud.reserve(count);
  for (int index = 0; index < count; ++index) {
    cloud.push_back(Point(5.0f * float(index),
                          2.0f * float(index % 4),
                          0.5f * float((index * 3) % 5)));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makePlanarCloud(int count) {
  Cloud cloud;
  for (int index = 0; index < count; ++index) {
    cloud.push_back(Point(float(index % 5) - 2.0f,
                          float(index / 5) - 1.5f,
                          0.0f));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makeCollinearCloud(int count) {
  Cloud cloud;
  for (int index = 0; index < count; ++index) {
    const float value = 0.25f * float(index);
    cloud.push_back(Point(value, 2.0f * value, -0.5f * value));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makeCoincidentCloud(int count) {
  Cloud cloud;
  for (int index = 0; index < count; ++index)
    cloud.push_back(Point(1.0f, -2.0f, 0.5f));
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Eigen::Matrix4f rigid(float radians, const Eigen::Vector3f& translation) {
  Eigen::Matrix4f transform = Eigen::Matrix4f::Identity();
  const float cosine = std::cos(radians);
  const float sine = std::sin(radians);
  transform(0, 0) = cosine;
  transform(0, 1) = -sine;
  transform(1, 0) = sine;
  transform(1, 1) = cosine;
  transform.block<3, 1>(0, 3) = translation;
  return transform;
}

Cloud transformed(const Cloud& source, const Eigen::Matrix4f& transform) {
  Cloud target;
  pcl::transformPointCloud(source, target, transform);
  target.width = static_cast<std::uint32_t>(target.size());
  target.height = 1;
  target.is_dense = true;
  return target;
}

void expectRigidNear(const Eigen::Matrix4f& actual,
                     const Eigen::Matrix4f& expected,
                     double tolerance = 2e-3) {
  EXPECT_LT(double((actual.block<3, 3>(0, 0) - expected.block<3, 3>(0, 0)).norm()),
            tolerance);
  EXPECT_LT(double((actual.block<3, 1>(0, 3) - expected.block<3, 1>(0, 3)).norm()),
            tolerance);
}

IcpOptions defaultOptions() {
  IcpOptions options;
  options.max_correspondence_distance_m = 2.0;
  options.max_iterations = 12;
  options.transformation_epsilon_m2 = 1e-10;
  options.rotation_epsilon_cos = 0.9999999;
  options.relative_fitness_epsilon = 1e-6;
  return options;
}

}  // namespace

TEST(IcpConvergence, TransformRequiresTranslationAndRotationButFitnessUsesOr) {
  IcpOptions options = defaultOptions();
  options.transformation_epsilon_m2 = 0.01;
  options.rotation_epsilon_cos = 0.999;
  options.relative_fitness_epsilon = 0.02;

  const auto translation_only = scan_odometry::evaluateIcpConvergence(
      rigid(0.2f, Eigen::Vector3f::Zero()), 4.0, std::nullopt, options);
  EXPECT_TRUE(translation_only.translation_stable);
  EXPECT_FALSE(translation_only.rotation_stable);
  EXPECT_FALSE(translation_only.transform_stable);
  EXPECT_FALSE(translation_only.fitness_stable);
  EXPECT_FALSE(translation_only.stable);

  const auto fitness = scan_odometry::evaluateIcpConvergence(
      rigid(0.2f, Eigen::Vector3f(1.0f, 0.0f, 0.0f)), 4.04, 4.0, options);
  EXPECT_FALSE(fitness.transform_stable);
  EXPECT_TRUE(fitness.fitness_stable);
  EXPECT_TRUE(fitness.stable);
}

TEST(IcpConvergence, HandlesFirstIterationZeroMseAndNonFiniteValues) {
  IcpOptions options = defaultOptions();
  const Eigen::Matrix4f unstable = rigid(0.2f, Eigen::Vector3f(1.0f, 0.0f, 0.0f));

  const auto first =
      scan_odometry::evaluateIcpConvergence(unstable, 1.0, std::nullopt, options);
  EXPECT_TRUE(first.valid);
  EXPECT_FALSE(first.fitness_stable);

  EXPECT_TRUE(scan_odometry::evaluateIcpConvergence(unstable, 0.0, 0.0, options)
                  .fitness_stable);
  EXPECT_FALSE(scan_odometry::evaluateIcpConvergence(unstable, 1e-9, 0.0, options)
                   .fitness_stable);
  EXPECT_FALSE(scan_odometry::evaluateIcpConvergence(
                   unstable, std::numeric_limits<double>::infinity(), 1.0, options)
                   .valid);
  EXPECT_FALSE(scan_odometry::evaluateIcpConvergence(
                   unstable, 1.0, std::numeric_limits<double>::quiet_NaN(), options)
                   .valid);
}

TEST(PclIcpPipeline, IdentityAndSmallInitialGuessConverge) {
  const Cloud source = makeCloud(32, 0x12345678ULL);
  const PipelineResult identity =
      scan_odometry::runPclIcp(source, source, defaultOptions());
  ASSERT_EQ(identity.status, ResultStatus::Estimated);
  EXPECT_EQ(identity.mode, Mode::PclIcp);
  EXPECT_TRUE(identity.search_call_attempted);
  EXPECT_TRUE(identity.call_attempted);
  EXPECT_TRUE(identity.converged);
  EXPECT_EQ(identity.iteration_count, 1u);
  EXPECT_EQ(identity.source_transform_call_count, 2u);
  expectRigidNear(identity.estimated_pose, Eigen::Matrix4f::Identity());

  const Eigen::Matrix4f truth =
      rigid(0.04f, Eigen::Vector3f(0.12f, -0.06f, 0.03f));
  const Cloud target = transformed(source, truth);
  IcpOptions options = defaultOptions();
  options.initial_pose = rigid(0.02f, Eigen::Vector3f(0.05f, -0.02f, 0.01f));
  const PipelineResult small_guess =
      scan_odometry::runPclIcp(source, target, options);
  ASSERT_EQ(small_guess.status, ResultStatus::Estimated);
  EXPECT_TRUE(small_guess.converged);
  expectRigidNear(small_guess.estimated_pose, truth);
  EXPECT_EQ(small_guess.source_transform_call_count,
            1u + small_guess.iteration_count);
}

TEST(PclIcpPipeline, DistanceGateUsesMetresWhileCorrespondenceDistanceIsSquaredMetres) {
  const Cloud source = makeSeparatedCloud(20);
  const Eigen::Matrix4f truth = rigid(0.0f, Eigen::Vector3f(0.2f, 0.0f, 0.0f));
  const Cloud target = transformed(source, truth);

  IcpOptions accepted = defaultOptions();
  accepted.max_correspondence_distance_m = 0.25;
  accepted.max_iterations = 1;
  accepted.transformation_epsilon_m2 = 1.0;
  const PipelineResult success = scan_odometry::runPclIcp(source, target, accepted);
  ASSERT_EQ(success.status, ResultStatus::Estimated);
  EXPECT_NEAR(success.last_search_mean_squared_distance_m2, 0.04, 1e-4);

  IcpOptions rejected = accepted;
  rejected.max_correspondence_distance_m = 0.19;
  const PipelineResult insufficient =
      scan_odometry::runPclIcp(source, target, rejected);
  EXPECT_EQ(insufficient.status, ResultStatus::InsufficientCorrespondences);
  EXPECT_TRUE(insufficient.search_call_attempted);
  EXPECT_FALSE(insufficient.call_attempted);
  EXPECT_FALSE(insufficient.converged);
}

TEST(PclIcpPipeline, MaxIterationFailsUnlessTheLastAuthorizedIterationIsStable) {
  const Cloud source = makeCloud(32, 0x10293847ULL);
  const Eigen::Matrix4f truth =
      rigid(0.08f, Eigen::Vector3f(0.2f, -0.1f, 0.05f));
  const Cloud target = transformed(source, truth);

  IcpOptions non_converging = defaultOptions();
  non_converging.max_iterations = 1;
  non_converging.transformation_epsilon_m2 = 0.0;
  non_converging.rotation_epsilon_cos = 1.0;
  non_converging.relative_fitness_epsilon = 0.0;
  const PipelineResult failed =
      scan_odometry::runPclIcp(source, target, non_converging);
  EXPECT_EQ(failed.status, ResultStatus::MaxIterationsReached);
  EXPECT_FALSE(failed.converged);
  EXPECT_FALSE(failed.has_estimated_pose);
  EXPECT_EQ(failed.iteration_count, 1u);

  IcpOptions last_iteration = non_converging;
  last_iteration.initial_pose = truth;
  // RVV SVD may leave a small identity increment from floating-point reduction order;
  // this threshold is intentionally above that numerical noise and below the test motion.
  last_iteration.transformation_epsilon_m2 = 1e-4;
  last_iteration.rotation_epsilon_cos = 0.999;
  const PipelineResult success =
      scan_odometry::runPclIcp(source, target, last_iteration);
  EXPECT_EQ(success.status, ResultStatus::Estimated);
  EXPECT_TRUE(success.converged);
  EXPECT_EQ(success.iteration_count, 1u);
}

// 回归测试：收敛门禁必须消费“本轮应用 T_delta 之后”的 residual。
//
// 机理：当 correspondence 稳定后，搜索得到的距离等价于上一轮更新后的 residual，
// 即 search_{k+1} == residual_k。因此若错误地用搜索前 MSE 判收敛，收敛判断会比
// 正确语义滞后一轮。本测试构造一个残差平台场景，使两种语义给出不同的收敛轮数。
TEST(PclIcpPipeline, ConvergenceUsesUpdatedResidualInsteadOfPreSearchDistance) {
  const Cloud source = makeCloud(32, 0x12345678ULL);
  const Eigen::Matrix4f motion =
      rigid(0.08f, Eigen::Vector3f(0.2f, -0.1f, 0.05f));
  // 目标缺少尾部一个点，残差不会归零，从而形成可观察的残差平台。
  Cloud target = transformed(source, motion);
  target.resize(target.size() - 1);
  target.width = static_cast<std::uint32_t>(target.size());
  target.height = 1;
  target.is_dense = true;

  IcpOptions options = defaultOptions();
  options.max_correspondence_distance_m = 2.0;
  // 关闭 transform 门禁，使本轮只能由 fitness 条件决定收敛，从而单独检验 MSE 语义。
  options.transformation_epsilon_m2 = 0.0;
  options.rotation_epsilon_cos = 1.0;
  options.relative_fitness_epsilon = 1e-3;
  options.residual_max_m2 = 1.0;

  // 第 2 轮结束时残差仍在变化，尚未收敛。
  IcpOptions two_iterations = options;
  two_iterations.max_iterations = 2;
  const PipelineResult second =
      scan_odometry::runPclIcp(source, target, two_iterations);
  ASSERT_EQ(second.status, ResultStatus::MaxIterationsReached);
  ASSERT_FALSE(second.converged);

  // 第 3 轮更新后的 residual 相对上一轮 residual 已稳定，必须在本轮收敛。
  // 若错误地使用搜索前 MSE，则第 3 轮仍不稳定，会推迟到第 4 轮。
  IcpOptions three_iterations = options;
  three_iterations.max_iterations = 3;
  const PipelineResult third =
      scan_odometry::runPclIcp(source, target, three_iterations);
  ASSERT_EQ(third.status, ResultStatus::Estimated);
  EXPECT_TRUE(third.converged);
  EXPECT_EQ(third.iteration_count, 3u);

  // 直接锁定收敛输入的来源：当前轮的 residual 必须与上一轮 residual 满足 fitness 阈值。
  const double previous_residual = second.mean_squared_residual_m2;
  const double current_residual = third.mean_squared_residual_m2;
  ASSERT_GT(previous_residual, 0.0);
  EXPECT_LE(std::abs(current_residual - previous_residual) / previous_residual,
            options.relative_fitness_epsilon);

  // 同一轮中“搜索前 MSE”和“更新后 residual”是两个不同的量；前者只能作为诊断字段。
  IcpOptions one_iteration = options;
  one_iteration.max_iterations = 1;
  const PipelineResult first =
      scan_odometry::runPclIcp(source, target, one_iteration);
  ASSERT_EQ(first.status, ResultStatus::MaxIterationsReached);
  EXPECT_GT(first.last_search_mean_squared_distance_m2,
            5.0 * first.mean_squared_residual_m2);
}

TEST(PclIcpPipeline, InitialPoseAndDeltasComposeByLeftMultiplication) {
  const Cloud source = makeCloud(40, 0xabcdef01ULL);
  const Eigen::Matrix4f truth =
      rigid(0.10f, Eigen::Vector3f(0.3f, -0.15f, 0.08f));
  const Cloud target = transformed(source, truth);
  IcpOptions options = defaultOptions();
  options.initial_pose = rigid(-0.03f, Eigen::Vector3f(-0.08f, 0.04f, -0.02f));
  options.max_correspondence_distance_m = 1.5;

  const PipelineResult result = scan_odometry::runPclIcp(source, target, options);
  ASSERT_EQ(result.status, ResultStatus::Estimated);
  ASSERT_TRUE(result.converged);
  expectRigidNear(result.estimated_pose, truth, 4e-3);
  EXPECT_EQ(result.source_transform_call_count, 1u + result.iteration_count);
}

TEST(PclIcpPipeline, DegenerateAndInvalidInputsNeverSucceed) {
  const Eigen::Matrix4f truth =
      rigid(0.03f, Eigen::Vector3f(0.1f, -0.04f, 0.02f));
  for (const Cloud& source : {makeCollinearCloud(20), makeCoincidentCloud(20)}) {
    const PipelineResult result =
        scan_odometry::runPclIcp(source, transformed(source, truth), defaultOptions());
    EXPECT_EQ(result.status, ResultStatus::Degenerate);
    EXPECT_TRUE(result.search_call_attempted);
    EXPECT_FALSE(result.call_attempted);
    EXPECT_FALSE(result.converged);
  }

  Cloud non_finite = makeCloud(20, 0x11112222ULL);
  non_finite[0].z = std::numeric_limits<float>::infinity();
  EXPECT_EQ(scan_odometry::runPclIcp(non_finite, non_finite, defaultOptions()).status,
            ResultStatus::InvalidInput);

  Cloud valid = makeCloud(20, 0x33334444ULL);
  IcpOptions invalid_pose = defaultOptions();
  invalid_pose.initial_pose(0, 0) = std::numeric_limits<float>::quiet_NaN();
  EXPECT_EQ(scan_odometry::runPclIcp(valid, valid, invalid_pose).status,
            ResultStatus::InvalidInput);

  IcpOptions wrong_guess = defaultOptions();
  wrong_guess.initial_pose = rigid(0.0f, Eigen::Vector3f(100.0f, 0.0f, 0.0f));
  wrong_guess.max_correspondence_distance_m = 0.1;
  EXPECT_EQ(scan_odometry::runPclIcp(valid, valid, wrong_guess).status,
            ResultStatus::InsufficientCorrespondences);
}

TEST(PclIcpPipeline, PlanarNonCollinearInputCanConverge) {
  const Cloud source = makePlanarCloud(20);
  const Eigen::Matrix4f truth =
      rigid(0.03f, Eigen::Vector3f(0.08f, -0.03f, 0.02f));
  const PipelineResult result =
      scan_odometry::runPclIcp(source, transformed(source, truth), defaultOptions());
  ASSERT_EQ(result.status, ResultStatus::Estimated);
  EXPECT_TRUE(result.converged);
  expectRigidNear(result.estimated_pose, truth, 3e-3);
}

TEST(PclIcpPipeline, TimingsAreSeparateAndRegistrationTotalIsAPlusB) {
  const Cloud source = makeCloud(24, 0x55667788ULL);
  const Cloud target = transformed(
      source, rigid(0.03f, Eigen::Vector3f(0.1f, -0.04f, 0.02f)));
  const PipelineResult result =
      scan_odometry::runPclIcp(source, target, defaultOptions());
  ASSERT_EQ(result.status, ResultStatus::Estimated);
  EXPECT_GE(result.timing.correspondence_build_ms, 0.0);
  EXPECT_GE(result.timing.covariance_rank_ms, 0.0);
  EXPECT_GE(result.timing.rigid_svd_ms, 0.0);
  EXPECT_GE(result.timing.source_transform_ms, 0.0);
  EXPECT_GE(result.timing.residual_calculation_ms, 0.0);
  EXPECT_GE(result.timing.convergence_check_ms, 0.0);
  EXPECT_DOUBLE_EQ(result.timing.registration_total_ms,
                   result.timing.correspondence_build_ms +
                       result.timing.rigid_svd_ms);
}

TEST(ModeIdentity, ProvidedAndPclIcpResultsCannotBeConfused) {
  const Cloud source = makeCloud(24, 0x77889900ULL);
  const Eigen::Matrix4f truth =
      rigid(0.02f, Eigen::Vector3f(0.06f, -0.02f, 0.01f));
  const Cloud target = transformed(source, truth);
  std::vector<scan_odometry::CorrespondenceRow> rows;
  for (std::size_t index = 0; index < source.size(); ++index) {
    const Eigen::Vector3f delta = source[index].getVector3fMap() -
                                  target[index].getVector3fMap();
    rows.push_back({static_cast<int>(index),
                    static_cast<int>(index),
                    static_cast<double>(delta.squaredNorm())});
  }
  const PipelineResult provided = scan_odometry::runProvided(
      source, target, rows, scan_odometry::ProvidedOptions{});
  const PipelineResult icp = scan_odometry::runPclIcp(source, source, defaultOptions());
  ASSERT_EQ(provided.status, ResultStatus::Estimated);
  ASSERT_EQ(icp.status, ResultStatus::Estimated);
  EXPECT_EQ(provided.mode, Mode::Provided);
  EXPECT_EQ(icp.mode, Mode::PclIcp);
  EXPECT_NE(provided.mode, icp.mode);
}
