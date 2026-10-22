// ScanOdometry 输入文件身份与 frame-pair canonical SHA-256。
//
// 本文件属于 app-local 合同支撑：它核对 manifest 传入的文件摘要，并重算当前
// frame-pair 的兼容身份。它不实现 PCL 算法，也不提供性能或 RVV 路径证据。

#ifndef SCAN_ODOMETRY_IDENTITY_H
#define SCAN_ODOMETRY_IDENTITY_H

#include <array>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace scan_odometry::identity {

inline std::uint32_t rotateRight(std::uint32_t value, unsigned amount)
{
  return (value >> amount) | (value << (32U - amount));
}

inline std::string sha256(const std::vector<std::uint8_t>& input)
{
  static constexpr std::array<std::uint32_t, 64> constants = {
      0x428a2f98U, 0x71374491U, 0xb5c0fbcfU, 0xe9b5dba5U,
      0x3956c25bU, 0x59f111f1U, 0x923f82a4U, 0xab1c5ed5U,
      0xd807aa98U, 0x12835b01U, 0x243185beU, 0x550c7dc3U,
      0x72be5d74U, 0x80deb1feU, 0x9bdc06a7U, 0xc19bf174U,
      0xe49b69c1U, 0xefbe4786U, 0x0fc19dc6U, 0x240ca1ccU,
      0x2de92c6fU, 0x4a7484aaU, 0x5cb0a9dcU, 0x76f988daU,
      0x983e5152U, 0xa831c66dU, 0xb00327c8U, 0xbf597fc7U,
      0xc6e00bf3U, 0xd5a79147U, 0x06ca6351U, 0x14292967U,
      0x27b70a85U, 0x2e1b2138U, 0x4d2c6dfcU, 0x53380d13U,
      0x650a7354U, 0x766a0abbU, 0x81c2c92eU, 0x92722c85U,
      0xa2bfe8a1U, 0xa81a664bU, 0xc24b8b70U, 0xc76c51a3U,
      0xd192e819U, 0xd6990624U, 0xf40e3585U, 0x106aa070U,
      0x19a4c116U, 0x1e376c08U, 0x2748774cU, 0x34b0bcb5U,
      0x391c0cb3U, 0x4ed8aa4aU, 0x5b9cca4fU, 0x682e6ff3U,
      0x748f82eeU, 0x78a5636fU, 0x84c87814U, 0x8cc70208U,
      0x90befffaU, 0xa4506cebU, 0xbef9a3f7U, 0xc67178f2U};
  std::vector<std::uint8_t> message = input;
  const std::uint64_t bit_size = static_cast<std::uint64_t>(message.size()) * 8U;
  message.push_back(0x80U);
  while ((message.size() % 64U) != 56U) message.push_back(0U);
  for (int shift = 56; shift >= 0; shift -= 8)
    message.push_back(static_cast<std::uint8_t>((bit_size >> shift) & 0xffU));

  std::array<std::uint32_t, 8> hash = {
      0x6a09e667U, 0xbb67ae85U, 0x3c6ef372U, 0xa54ff53aU,
      0x510e527fU, 0x9b05688cU, 0x1f83d9abU, 0x5be0cd19U};
  for (std::size_t offset = 0; offset < message.size(); offset += 64U) {
    std::array<std::uint32_t, 64> words{};
    for (std::size_t index = 0; index < 16; ++index) {
      const std::size_t position = offset + index * 4U;
      words[index] = (static_cast<std::uint32_t>(message[position]) << 24U) |
                     (static_cast<std::uint32_t>(message[position + 1]) << 16U) |
                     (static_cast<std::uint32_t>(message[position + 2]) << 8U) |
                     static_cast<std::uint32_t>(message[position + 3]);
    }
    for (std::size_t index = 16; index < 64; ++index) {
      const std::uint32_t s0 = rotateRight(words[index - 15], 7) ^
                               rotateRight(words[index - 15], 18) ^
                               (words[index - 15] >> 3U);
      const std::uint32_t s1 = rotateRight(words[index - 2], 17) ^
                               rotateRight(words[index - 2], 19) ^
                               (words[index - 2] >> 10U);
      words[index] = words[index - 16] + s0 + words[index - 7] + s1;
    }
    auto [a, b, c, d, e, f, g, h] = hash;
    for (std::size_t index = 0; index < 64; ++index) {
      const std::uint32_t sigma1 = rotateRight(e, 6) ^ rotateRight(e, 11) ^ rotateRight(e, 25);
      const std::uint32_t choose = (e & f) ^ ((~e) & g);
      const std::uint32_t temp1 = h + sigma1 + choose + constants[index] + words[index];
      const std::uint32_t sigma0 = rotateRight(a, 2) ^ rotateRight(a, 13) ^ rotateRight(a, 22);
      const std::uint32_t majority = (a & b) ^ (a & c) ^ (b & c);
      const std::uint32_t temp2 = sigma0 + majority;
      h = g;
      g = f;
      f = e;
      e = d + temp1;
      d = c;
      c = b;
      b = a;
      a = temp1 + temp2;
    }
    hash[0] += a;
    hash[1] += b;
    hash[2] += c;
    hash[3] += d;
    hash[4] += e;
    hash[5] += f;
    hash[6] += g;
    hash[7] += h;
  }
  std::ostringstream output;
  output << std::hex << std::setfill('0');
  for (const std::uint32_t value : hash) output << std::setw(8) << value;
  return output.str();
}

inline std::string sha256(const std::string& input)
{
  return sha256(std::vector<std::uint8_t>(input.begin(), input.end()));
}

inline std::vector<std::uint8_t> readFileBytes(const std::filesystem::path& path)
{
  std::ifstream stream(path, std::ios::binary);
  if (!stream) throw std::runtime_error("cannot open input file: " + path.string());
  return {std::istreambuf_iterator<char>(stream), std::istreambuf_iterator<char>()};
}

inline std::string sha256File(const std::filesystem::path& path)
{
  return sha256(readFileBytes(path));
}

inline bool isSha256(const std::string& value)
{
  if (value.size() != 64) return false;
  for (const char character : value) {
    if (!((character >= '0' && character <= '9') ||
          (character >= 'a' && character <= 'f')))
      return false;
  }
  return true;
}

inline std::string sourceSha256(const std::string& dataset_id,
                               const std::string& frame_pair_id,
                               const std::string& mode,
                               const std::string& source_frame_id,
                               const std::string& target_frame_id,
                               const std::string& source_cloud_sha256,
                               const std::string& target_cloud_sha256,
                               const std::optional<std::string>& correspondence_sha256)
{
  std::ostringstream value;
  value << "{";
  if (mode == "provided") {
    if (!correspondence_sha256.has_value())
      throw std::invalid_argument("provided source identity needs correspondence SHA-256");
    value << "\"correspondence_sha256\":\"" << *correspondence_sha256 << "\",";
  }
  else if (mode != "pcl_icp") {
    throw std::invalid_argument("unknown mode for source identity");
  }
  value << "\"dataset_id\":\"" << dataset_id
        << "\",\"frame_pair_id\":\"" << frame_pair_id
        << "\",\"mode\":\"" << mode
        << "\",\"schema_version\":1"
        << ",\"source_cloud_sha256\":\"" << source_cloud_sha256
        << "\",\"source_frame_id\":\"" << source_frame_id
        << "\",\"target_cloud_sha256\":\"" << target_cloud_sha256
        << "\",\"target_frame_id\":\"" << target_frame_id << "\"}";
  return sha256(value.str());
}

}  // namespace scan_odometry::identity

#endif  // SCAN_ODOMETRY_IDENTITY_H
