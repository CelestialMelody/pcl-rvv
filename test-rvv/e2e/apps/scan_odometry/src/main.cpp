// ScanOdometry app-local developer preview entry.
//
// 输入身份必须来自已校验的 frame manifest：应用读取 source/target PCD 和 provided TSV，
// 重算原始字节 SHA-256 与 canonical pair identity，再把同一组真实字段写入 JSONL。这里不
// 读取 YAML 或共享 runner；正式共享 QEMU/板卡接入仍由后续阶段负责。

#include "scan_odometry/cli.h"
#include "scan_odometry/identity.h"
#include "scan_odometry/pipeline.h"
#include "scan_odometry/serialization.h"

#include <Eigen/Core>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;
using scan_odometry::cli::Arguments;
using scan_odometry::cli::parseArguments;

double elapsedMilliseconds(Clock::time_point start)
{
  return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

const std::string& require(const Arguments& arguments, const std::string& name)
{
  const auto found = arguments.find(name);
  if (found == arguments.end() || found->second.empty())
    throw std::invalid_argument("missing required argument: " + name);
  return found->second;
}

std::size_t parseSize(const Arguments& arguments, const std::string& name)
{
  const std::string& raw = require(arguments, name);
  if (raw.empty() || raw.find_first_not_of("0123456789") != std::string::npos)
    throw std::invalid_argument("invalid integer argument: " + name);
  std::size_t consumed = 0;
  unsigned long long value = 0;
  try {
    value = std::stoull(raw, &consumed);
  }
  catch (const std::exception&) {
    throw std::invalid_argument("invalid integer argument: " + name);
  }
  if (consumed != raw.size() || value > std::numeric_limits<std::size_t>::max())
    throw std::invalid_argument("invalid integer argument: " + name);
  return static_cast<std::size_t>(value);
}

double parseDouble(const std::string& raw, const std::string& name)
{
  std::size_t consumed = 0;
  double value = 0.0;
  try {
    value = std::stod(raw, &consumed);
  }
  catch (const std::exception&) {
    throw std::invalid_argument("invalid numeric argument: " + name);
  }
  if (consumed != raw.size() || !std::isfinite(value))
    throw std::invalid_argument("invalid numeric argument: " + name);
  return value;
}

std::optional<Eigen::Matrix4f> parseTruthPose(const Arguments& arguments)
{
  const auto found = arguments.find("--truth-pose");
  if (found == arguments.end()) return std::nullopt;
  std::stringstream stream(found->second);
  std::vector<float> values;
  std::string item;
  while (std::getline(stream, item, ',')) {
    if (item.empty()) throw std::invalid_argument("truth pose contains an empty element");
    values.push_back(static_cast<float>(parseDouble(item, "--truth-pose")));
  }
  if (values.size() != 16) throw std::invalid_argument("truth pose must contain 16 values");
  Eigen::Matrix4f pose;
  for (int row = 0; row < 4; ++row)
    for (int column = 0; column < 4; ++column)
      pose(row, column) = values[static_cast<std::size_t>(row * 4 + column)];
  if (!pose.allFinite() ||
      (pose.row(3) - Eigen::RowVector4f(0.0F, 0.0F, 0.0F, 1.0F)).norm() > 1e-5F)
    throw std::invalid_argument("truth pose is not a finite homogeneous matrix");
  return pose;
}

scan_odometry::Cloud loadAsciiPcd(const std::filesystem::path& path)
{
  std::ifstream stream(path);
  if (!stream) throw std::invalid_argument("cannot open source/target PCD: " + path.string());
  std::size_t declared_points = 0;
  bool saw_data = false;
  std::string line;
  scan_odometry::Cloud cloud;
  while (std::getline(stream, line)) {
    if (!saw_data) {
      std::stringstream header(line);
      std::string key;
      header >> key;
      if (key == "POINTS") {
        unsigned long long count = 0;
        if (!(header >> count) || count > std::numeric_limits<std::size_t>::max())
          throw std::invalid_argument("PCD POINTS is invalid: " + path.string());
        declared_points = static_cast<std::size_t>(count);
      }
      else if (key == "DATA") {
        std::string format;
        header >> format;
        if (format != "ascii") throw std::invalid_argument("PCD must use DATA ascii");
        saw_data = true;
        cloud.reserve(declared_points);
      }
      continue;
    }

    if (line.empty()) continue;
    std::stringstream values(line);
    float x = 0.0F, y = 0.0F, z = 0.0F;
    std::string extra;
    if (!(values >> x >> y >> z) || (values >> extra) ||
        !std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z))
      throw std::invalid_argument("PCD data row is invalid: " + path.string());
    cloud.emplace_back(x, y, z);
  }
  if (!saw_data || cloud.size() != declared_points || cloud.empty())
    throw std::invalid_argument("PCD data count is inconsistent: " + path.string());
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

int parseIndex(const std::string& raw, const std::string& name)
{
  const Arguments arguments{{"--value", raw}};
  const std::size_t value = parseSize(arguments, "--value");
  if (value > static_cast<std::size_t>(std::numeric_limits<int>::max()))
    throw std::invalid_argument("integer argument is too large: " + name);
  return static_cast<int>(value);
}

std::vector<scan_odometry::CorrespondenceRow> loadCorrespondences(
    const std::filesystem::path& path,
    const scan_odometry::Cloud& source,
    const scan_odometry::Cloud& target)
{
  std::ifstream stream(path);
  if (!stream) throw std::invalid_argument("cannot open correspondence TSV: " + path.string());
  std::vector<scan_odometry::CorrespondenceRow> rows;
  std::string line;
  int previous_query = -1;
  while (std::getline(stream, line)) {
    const std::size_t first_tab = line.find('\t');
    const std::size_t second_tab =
        line.find('\t', first_tab == std::string::npos ? 0 : first_tab + 1);
    if (first_tab == std::string::npos || second_tab == std::string::npos ||
        line.find('\t', second_tab + 1) != std::string::npos)
      throw std::invalid_argument("correspondence TSV row must have three columns");
    const int query = parseIndex(line.substr(0, first_tab), "query_index");
    const int match = parseIndex(
        line.substr(first_tab + 1, second_tab - first_tab - 1), "match_index");
    const double declared = parseDouble(line.substr(second_tab + 1), "correspondence distance");
    if (query <= previous_query || static_cast<std::size_t>(query) >= source.size() ||
        static_cast<std::size_t>(match) >= target.size() || declared < 0.0)
      throw std::invalid_argument("correspondence TSV index/order is invalid");
    const Eigen::Vector3f delta = source[static_cast<std::size_t>(query)].getVector3fMap() -
                                  target[static_cast<std::size_t>(match)].getVector3fMap();
    const double tolerance = std::max(1e-5, std::abs(declared) * 1e-6);
    if (std::abs(static_cast<double>(delta.squaredNorm()) - declared) > tolerance)
      throw std::invalid_argument("correspondence TSV distance does not match cloud data");
    rows.push_back({query, match, declared});
    previous_query = query;
  }
  return rows;
}

void requireShaMatch(const std::string& expected,
                     const std::string& actual,
                     const std::string& name)
{
  if (!scan_odometry::identity::isSha256(expected) || expected != actual)
    throw std::invalid_argument(name + " does not match its canonical value");
}

}  // namespace

int main(int argc, char** argv)
{
  try {
    const Arguments arguments = parseArguments(argc, argv);
    const scan_odometry::Mode mode = scan_odometry::parseMode(arguments.at("--mode"));
    const std::filesystem::path source_path = require(arguments, "--source-pcd");
    const std::filesystem::path target_path = require(arguments, "--target-pcd");
    const std::string dataset_id = require(arguments, "--dataset-id");
    const std::string frame_pair_id = require(arguments, "--frame-pair-id");
    const std::size_t sequence_index = parseSize(arguments, "--sequence-index");
    const std::string source_frame_id = require(arguments, "--source-frame-id");
    const std::string target_frame_id = require(arguments, "--target-frame-id");
    const std::string expected_source_sha256 = require(arguments, "--source-sha256");
    const std::string expected_source_cloud_sha256 = require(arguments, "--source-cloud-sha256");
    const std::string expected_target_cloud_sha256 = require(arguments, "--target-cloud-sha256");
    const std::string expected_pair = dataset_id + ":" + std::to_string(sequence_index) + ":" +
                                      source_frame_id + "->" + target_frame_id;
    if (frame_pair_id != expected_pair)
      throw std::invalid_argument("frame_pair_id does not match source/target frame IDs");

    const auto full_start = Clock::now();
    scan_odometry::PipelineTiming input_timing;
    const auto io_start = Clock::now();
    const std::string source_cloud_sha256 = scan_odometry::identity::sha256File(source_path);
    const std::string target_cloud_sha256 = scan_odometry::identity::sha256File(target_path);
    input_timing.io_ms += elapsedMilliseconds(io_start);
    requireShaMatch(expected_source_cloud_sha256, source_cloud_sha256, "source_cloud_sha256");
    requireShaMatch(expected_target_cloud_sha256, target_cloud_sha256, "target_cloud_sha256");

    std::optional<std::string> correspondence_sha256;
    std::filesystem::path correspondence_path;
    if (mode == scan_odometry::Mode::Provided) {
      correspondence_path = require(arguments, "--correspondence-tsv");
      const std::string actual = scan_odometry::identity::sha256File(correspondence_path);
      correspondence_sha256 = actual;
      requireShaMatch(require(arguments, "--correspondence-sha256"), actual,
                      "correspondence_sha256");
    }
    else if (arguments.count("--correspondence-tsv") || arguments.count("--correspondence-sha256")) {
      throw std::invalid_argument("pcl_icp must not carry correspondence identity arguments");
    }

    const std::string canonical_source_sha256 = scan_odometry::identity::sourceSha256(
        dataset_id, frame_pair_id, arguments.at("--mode"), source_frame_id, target_frame_id,
        source_cloud_sha256, target_cloud_sha256, correspondence_sha256);
    requireShaMatch(expected_source_sha256, canonical_source_sha256, "source_sha256");

    const auto load_start = Clock::now();
    const scan_odometry::Cloud source = loadAsciiPcd(source_path);
    const scan_odometry::Cloud target = loadAsciiPcd(target_path);
    std::vector<scan_odometry::CorrespondenceRow> rows;
    if (mode == scan_odometry::Mode::Provided)
      rows = loadCorrespondences(correspondence_path, source, target);
    input_timing.load_decode_ms += elapsedMilliseconds(load_start);

    scan_odometry::PipelineResult result;
    if (mode == scan_odometry::Mode::Provided) {
      scan_odometry::ProvidedOptions options;
      options.distance_tolerance_m2 = parseDouble(
          require(arguments, "--distance-tolerance-m2"), "--distance-tolerance-m2");
      result = scan_odometry::runProvided(source, target, rows, options);
    }
    else {
      result = scan_odometry::runPclIcp(source, target, scan_odometry::IcpOptions{});
    }
    result.timing.io_ms += input_timing.io_ms;
    result.timing.load_decode_ms += input_timing.load_decode_ms;

    scan_odometry::OutputRecord record;
    record.identity.dataset_id = dataset_id;
    record.identity.frame_pair_id = frame_pair_id;
    record.identity.sequence_index = sequence_index;
    record.identity.source_frame_id = source_frame_id;
    record.identity.target_frame_id = target_frame_id;
    record.identity.source_cloud_sha256 = source_cloud_sha256;
    record.identity.target_cloud_sha256 = target_cloud_sha256;
    record.identity.correspondence_sha256 = correspondence_sha256;
    record.identity.source_sha256 = canonical_source_sha256;
    record.identity.target_sha256 = target_cloud_sha256;
    record.result = result;

    const std::optional<Eigen::Matrix4f> truth = parseTruthPose(arguments);
    record.truth_error.present = truth.has_value() && result.has_estimated_pose;
    if (record.truth_error.present) {
      const Eigen::Matrix4f delta_pose = result.estimated_pose.inverse() * *truth;
      const double cosine = std::clamp(
          (static_cast<double>(delta_pose.block<3, 3>(0, 0).trace()) - 1.0) / 2.0,
          -1.0, 1.0);
      record.truth_error.rotation_error_rad = std::acos(cosine);
      record.truth_error.translation_error_m =
          static_cast<double>(delta_pose.block<3, 1>(0, 3).norm());
    }
    record.result.timing.full_e2e_ms = elapsedMilliseconds(full_start);
    record.stage = scan_odometry::aggregateStageTiming(record.result.timing);
    record.attribution = scan_odometry::aggregateAttributionTiming(record.result.timing);

    std::cout << scan_odometry::serializeOutputJsonl(record) << '\n';
    return result.status == scan_odometry::ResultStatus::Estimated ? 0 : 1;
  }
  catch (const std::exception& error) {
    std::cerr << "scan_odometry: " << error.what() << '\n';
    return 2;
  }
}
