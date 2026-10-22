#pragma once

#include <stdexcept>
#include <string>
#include <utility>

#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {

class AdapterError final : public std::runtime_error {
 public:
  AdapterError(ErrorCode code, std::string message)
      : std::runtime_error(std::move(message)), code_(code) {}

  ErrorCode code() const noexcept { return code_; }

 private:
  ErrorCode code_;
};

class DatasetAdapter {
 public:
  virtual ~DatasetAdapter() = default;
  virtual FrameInput load(const FrameSpec& spec) const = 0;
};

class PcdAdapter final : public DatasetAdapter {
 public:
  FrameInput load(const FrameSpec& spec) const override;
};

// SemanticKITTI 原始帧适配器：仅负责 little-endian .bin/.label 解码和
// 输入身份门禁；语义类别映射由 FrameSpec 冻结，实例编号为零时不进入实例指标。
class SemanticKittiAdapter final : public DatasetAdapter {
 public:
  FrameInput load(const FrameSpec& spec) const override;
};

ErrorStatus validateFrameInput(const FrameInput& input);

}  // namespace lidar_ground_cluster
