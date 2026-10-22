#include "lidar_ground_cluster/adapters.h"
#include "lidar_ground_cluster/metrics.h"
#include "lidar_ground_cluster/pipeline.h"
#include "lidar_ground_cluster/serialization.h"

#include <chrono>
#include <algorithm>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace lidar_ground_cluster {
namespace {

using Clock = std::chrono::steady_clock;

double elapsedMilliseconds(Clock::time_point start, Clock::time_point end) {
  return std::chrono::duration<double, std::milli>(end - start).count();
}

std::map<std::string, std::string> parseArguments(int argc, char** argv) {
  static const std::set<std::string> allowed = {
      "--pcd", "--truth", "--dataset-id", "--frame-id", "--source-sha256",
      "--truth-semantic", "--truth-instance", "--roi-min-x", "--roi-max-x",
      "--roi-min-y", "--roi-max-y", "--roi-min-z", "--roi-max-z",
      "--leaf-size", "--sac-model", "--sac-method",
      "--sac-distance-threshold", "--sac-max-iterations", "--sac-seed-policy",
      "--cluster-tolerance", "--cluster-min-size", "--cluster-max-size",
      "--timing-mode", "--adapter", "--data-root", "--point-sha256",
      "--label-sha256", "--ground-labels", "--obstacle-labels",
      "--ignore-labels"};
  std::map<std::string, std::string> values;
  for (int index = 1; index < argc; index += 2) {
    if (index + 1 >= argc || std::string(argv[index]).rfind("--", 0) != 0) {
      throw std::invalid_argument("arguments must be provided as --name value pairs");
    }
    const std::string name = argv[index];
    if (allowed.count(name) == 0) {
      throw std::invalid_argument("unknown argument: " + name);
    }
    if (!values.emplace(name, argv[index + 1]).second) {
      throw std::invalid_argument("duplicate argument: " + name);
    }
  }
  return values;
}

const std::string& require(const std::map<std::string, std::string>& values,
                           const std::string& name) {
  const auto found = values.find(name);
  if (found == values.end() || found->second.empty()) {
    throw std::invalid_argument("missing required argument: " + name);
  }
  return found->second;
}

double parseDouble(const std::map<std::string, std::string>& values,
                   const std::string& name) {
  std::size_t consumed = 0;
  const std::string& raw = require(values, name);
  const double value = std::stod(raw, &consumed);
  if (consumed != raw.size()) throw std::invalid_argument("invalid numeric argument: " + name);
  return value;
}

std::size_t parseSize(const std::map<std::string, std::string>& values,
                      const std::string& name) {
  std::size_t consumed = 0;
  const std::string& raw = require(values, name);
  if (raw.find_first_not_of("0123456789") != std::string::npos) {
    throw std::invalid_argument("invalid integer argument: " + name);
  }
  unsigned long long value = 0;
  try {
    value = std::stoull(raw, &consumed);
  } catch (const std::exception&) {
    throw std::invalid_argument("invalid integer argument: " + name);
  }
  if (consumed != raw.size() ||
      value > std::numeric_limits<std::size_t>::max()) {
    throw std::invalid_argument("invalid integer argument: " + name);
  }
  return static_cast<std::size_t>(value);
}

TruthAvailability parseTruth(const std::string& value) {
  if (value == "required") return TruthAvailability::Required;
  if (value == "optional") return TruthAvailability::Optional;
  if (value == "partial") return TruthAvailability::Partial;
  if (value == "absent") return TruthAvailability::Absent;
  throw std::invalid_argument("invalid truth capability: " + value);
}

std::vector<std::uint16_t> parseLabels(
    const std::map<std::string, std::string>& values,
    const std::string& name) {
  const std::string& raw = require(values, name);
  std::vector<std::uint16_t> result;
  std::size_t begin = 0;
  while (begin < raw.size()) {
    const std::size_t end = raw.find(',', begin);
    const std::string item = raw.substr(begin, end - begin);
    if (item.empty() || item.find_first_not_of("0123456789") != std::string::npos)
      throw std::invalid_argument("invalid label mapping argument: " + name);
    std::size_t consumed = 0;
    const unsigned long value = std::stoul(item, &consumed);
    if (consumed != item.size() || value > 65535U)
      throw std::invalid_argument("invalid label mapping argument: " + name);
    result.push_back(static_cast<std::uint16_t>(value));
    if (end == std::string::npos) break;
    begin = end + 1;
  }
  if (result.empty()) throw std::invalid_argument("label mapping argument is empty: " + name);
  return result;
}

FrameSpec makeFrameSpec(const std::map<std::string, std::string>& values) {
  FrameSpec spec;
  spec.point_cloud_path = require(values, "--pcd");
  spec.truth_path = require(values, "--truth");
  spec.metadata = {require(values, "--dataset-id"),
                   require(values, "--frame-id"),
                   require(values, "--source-sha256")};
  spec.truth = {parseTruth(require(values, "--truth-semantic")),
                parseTruth(require(values, "--truth-instance"))};
  auto point_hash = values.find("--point-sha256");
  auto label_hash = values.find("--label-sha256");
  if (point_hash != values.end()) spec.point_cloud_sha256 = point_hash->second;
  if (label_hash != values.end()) spec.truth_sha256 = label_hash->second;
  spec.adapter = require(values, "--adapter");
  if (spec.adapter == "semantickitti") {
    spec.data_root = require(values, "--data-root");
    spec.ground_labels = parseLabels(values, "--ground-labels");
    spec.obstacle_labels = parseLabels(values, "--obstacle-labels");
    spec.ignore_labels = parseLabels(values, "--ignore-labels");
  } else if (spec.adapter != "synthetic_pcd") {
    throw std::invalid_argument("adapter only accepts synthetic_pcd/semantickitti");
  }
  return spec;
}

PipelineConfig makePipelineConfig(
    const std::map<std::string, std::string>& values) {
  PipelineConfig config;
  config.roi = {static_cast<float>(parseDouble(values, "--roi-min-x")),
                static_cast<float>(parseDouble(values, "--roi-max-x")),
                static_cast<float>(parseDouble(values, "--roi-min-y")),
                static_cast<float>(parseDouble(values, "--roi-max-y")),
                static_cast<float>(parseDouble(values, "--roi-min-z")),
                static_cast<float>(parseDouble(values, "--roi-max-z"))};
  config.leaf_size = static_cast<float>(parseDouble(values, "--leaf-size"));
  if (require(values, "--sac-model") != "plane" ||
      require(values, "--sac-method") != "ransac" ||
      require(values, "--sac-seed-policy") != "pcl_fixed_12345") {
    throw std::invalid_argument("SAC only accepts plane/ransac/pcl_fixed_12345");
  }
  config.sac_distance_threshold =
      parseDouble(values, "--sac-distance-threshold");
  const std::size_t sac_iterations =
      parseSize(values, "--sac-max-iterations");
  if (sac_iterations > static_cast<std::size_t>(
                           std::numeric_limits<int>::max())) {
    throw std::invalid_argument("integer argument out of int range: --sac-max-iterations");
  }
  config.sac_max_iterations = static_cast<int>(sac_iterations);
  config.cluster_tolerance = parseDouble(values, "--cluster-tolerance");
  config.cluster_min_size = parseSize(values, "--cluster-min-size");
  config.cluster_max_size = parseSize(values, "--cluster-max-size");
  return config;
}

TimingMode parseTimingMode(const std::map<std::string, std::string>& values) {
  const std::string& value = require(values, "--timing-mode");
  if (value == "correctness") return TimingMode::Correctness;
  if (value == "performance") return TimingMode::Performance;
  throw std::invalid_argument("timing-mode only accepts correctness/performance");
}

}  // namespace
}  // namespace lidar_ground_cluster

int main(int argc, char** argv) {
  using namespace lidar_ground_cluster;
  FrameResult result;
  FrameSpec spec;
  Clock::time_point full_start;
  bool full_started = false;
  try {
    const auto arguments = parseArguments(argc, argv);
    spec = makeFrameSpec(arguments);
    result.metadata = spec.metadata;
    const PipelineConfig config = makePipelineConfig(arguments);
    const TimingMode timing_mode = parseTimingMode(arguments);

    // 参数解析不计入 full_e2e；adapter 文件读取从这里开始进入计时边界。
    full_start = Clock::now();
    full_started = true;
    const FrameInput input = spec.adapter == "semantickitti"
                                 ? SemanticKittiAdapter().load(spec)
                                 : PcdAdapter().load(spec);
    result = LidarPipeline().run(input, config, timing_mode);
    if (result.status.ok() && timing_mode == TimingMode::Correctness) {
      result.quality = evaluateTruth(result, input);
      if (result.quality.status == QualityStatus::Failed) {
        result.status = ErrorStatus::error(
            ErrorCode::TruthEvaluationFailure,
            result.quality.errors.empty() ? "truth quality evaluation failed"
                                          : result.quality.errors.front());
      }
    }
  } catch (const AdapterError& error) {
    result.status = ErrorStatus::error(error.code(), error.what());
  } catch (const std::exception& error) {
    result.status = ErrorStatus::error(
        full_started ? ErrorCode::IoError : ErrorCode::InvalidArgument,
        error.what());
  }

  try {
    const Clock::time_point serialization_start = Clock::now();
    const std::string body = serializeResultBody(result);
    const Clock::time_point full_stop = Clock::now();
    const double serialization_ms =
        elapsedMilliseconds(serialization_start, full_stop);
    const double measured_full =
        full_started ? elapsedMilliseconds(full_start, full_stop) : serialization_ms;
    const double full_e2e_ms =
        std::max(measured_full, result.timings.compute_only_ms);
    std::cout << wrapTimedJsonl(body, full_e2e_ms, serialization_ms);
  } catch (const std::exception& error) {
    try {
      std::cout << serializeErrorJsonl(ErrorCode::SerializationFailure,
                                       error.what());
    } catch (const std::exception&) {
      std::cout << "{\"status\":\"error\",\"error\":{\"code\":"
                   "\"serialization_failure\",\"message\":"
                   "\"unable to serialize error\"},"
                   "\"serialization_ms\":0.000000,"
                   "\"full_e2e_ms\":0.000000}\n";
    }
    return 2;
  }
  return result.status.ok() ? 0 : 2;
}
