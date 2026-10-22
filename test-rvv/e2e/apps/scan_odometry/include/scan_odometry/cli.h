// ScanOdometry app-local 命令行合同。
//
// 共享 runner 会在板卡执行时追加 --timing-mode；该参数只属于进程执行合同，
// 不进入业务结果或 JSONL 字段。

#ifndef SCAN_ODOMETRY_CLI_H
#define SCAN_ODOMETRY_CLI_H

#include <map>
#include <set>
#include <stdexcept>
#include <string>

namespace scan_odometry::cli {

using Arguments = std::map<std::string, std::string>;

inline Arguments parseArguments(int argc, char** argv)
{
  static const std::set<std::string> allowed = {
      "--source-pcd", "--target-pcd", "--correspondence-tsv", "--dataset-id",
      "--frame-pair-id", "--sequence-index", "--source-frame-id", "--target-frame-id",
      "--source-cloud-sha256", "--target-cloud-sha256", "--source-sha256",
      "--correspondence-sha256", "--distance-tolerance-m2", "--truth-pose",
      "--timing-mode"};
  if (argc < 2 || std::string(argv[1]).rfind("--", 0) == 0)
    throw std::invalid_argument("mode must be the first positional argument");

  Arguments arguments{{"--mode", argv[1]}};
  for (int index = 2; index < argc; index += 2) {
    if (index + 1 >= argc || std::string(argv[index]).rfind("--", 0) != 0)
      throw std::invalid_argument("arguments must be provided as --name value pairs");
    const std::string name = argv[index];
    if (allowed.count(name) == 0)
      throw std::invalid_argument("unknown argument: " + name);
    if (!arguments.emplace(name, argv[index + 1]).second)
      throw std::invalid_argument("duplicate argument: " + name);
  }

  const auto timing = arguments.find("--timing-mode");
  if (timing != arguments.end() && timing->second != "correctness" &&
      timing->second != "performance")
    throw std::invalid_argument("timing-mode only accepts correctness/performance");
  return arguments;
}

}  // namespace scan_odometry::cli

#endif  // SCAN_ODOMETRY_CLI_H
