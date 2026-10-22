#!/usr/bin/env bash
# 应用开发回归：为 apps/<APP_ID> 交叉编译并在 QEMU 运行 C++ `--test` 回归。
#
# 这不是正式证据路径。它用 e2e 已认证 profile 的 install 作为 PCL common/Eigen 来源，并额外把
# PCL 源码树的 registration/features/search 等头文件根加入 include，以便在没有
# libpcl_registration 的情况下使用 header-only 的配准模板入口。
#
# 边界（必须记住）：
#   - 本脚本只产出 evidence_role=developer_preview 的 C++ 测试结果，performance_conclusion_allowed=false；
#   - 它绕过了 e2e 的 install 边界与 build identity，不能用于正式正确性/性能结论；
#   - 正式证据仍需共享 harness 完成两层身份绑定后，走正式 qemu_smoke / board 入口。
#
# 用法：
#   dev/qemu_dev_build.sh baseline|rvv --test
#
# 环境覆盖：
#   APP_ID   （默认 scan_odometry）
#   E2E_ROOT （默认由脚本位置推导）
#   JOBS     （默认 4）
#   SCAN_ODOMETRY_DEV_BUILD_ROOT（必填；必须指向尚不存在的独占构建根）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
E2E_ROOT="${E2E_ROOT:-$(cd "${APP_DIR}/../.." && pwd)}"
REPO_ROOT="$(cd "${E2E_ROOT}/../.." && pwd)"
APP_ID="${APP_ID:-$(basename "${APP_DIR}")}"

# 依赖根与 sysroot 从 test-rvv/config.mk 读取，避免在脚本里复制绝对路径。
CONFIG_MK="${REPO_ROOT}/test-rvv/config.mk"
RV_INSTALL_DIR="$(sed -n 's/^RV_INSTALL_DIR[[:space:]]*:=[[:space:]]*//p' "${CONFIG_MK}" | head -1)"
CROSS_COMPILE="$(sed -n 's/^CROSS_COMPILE[[:space:]]*:=[[:space:]]*//p' "${CONFIG_MK}" | head -1)"
: "${RV_INSTALL_DIR:?无法从 ${CONFIG_MK} 读取 RV_INSTALL_DIR}"
: "${CROSS_COMPILE:?无法从 ${CONFIG_MK} 读取 CROSS_COMPILE}"

QEMU="${QEMU_RISCV64:-/opt/qemu/bin/qemu-riscv64}"
JOBS="${JOBS:-4}"

usage() { sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

SIDE=""; BUILD_TEST=0
for arg in "$@"; do
  case "${arg}" in
    baseline|rvv) SIDE="${arg}" ;;
    --test) BUILD_TEST=1 ;;
    -h|--help) usage ;;
    *) echo "未知参数: ${arg}" >&2; usage ;;
  esac
done
[ -n "${SIDE}" ] || usage
[ "${BUILD_TEST}" -eq 1 ] || {
  echo "必须显式传入 --test；本脚本不再构建或运行独立应用 binary" >&2
  usage
}

case "${SIDE}" in
  baseline) RVV_DEFINE="" ;;
  rvv)      RVV_DEFINE="-D__RVV10__" ;;
esac

PROFILE_INSTALL="${E2E_ROOT}/build/profiles/${SIDE}/install"
[ -d "${PROFILE_INSTALL}" ] || {
  echo "[dev] 缺少 ${SIDE} profile: ${PROFILE_INSTALL}" >&2
  echo "[dev] 先运行: make -C test-rvv/e2e --no-print-directory build_${SIDE}" >&2
  exit 1
}

# PCL 源码树头文件根：registration 应用需要 header-only 的配准与相关模板入口。
PCL_HEADER_ROOTS=(
  registration features search kdtree sample_consensus filters common
)
SRC_INCLUDES=()
for module in "${PCL_HEADER_ROOTS[@]}"; do
  [ -d "${REPO_ROOT}/${module}/include" ] && SRC_INCLUDES+=("-I${REPO_ROOT}/${module}/include")
done

DEPS=(
  "${RV_INSTALL_DIR}/eigen-rvv/include/eigen3"
  "${RV_INSTALL_DIR}/boost/include"
  "${RV_INSTALL_DIR}/flann/include"
  "${RV_INSTALL_DIR}/lz4/include"
)
DEP_INCLUDES=(); DEP_LIBS=()
for dir in "${DEPS[@]}"; do DEP_INCLUDES+=("-I${dir}"); done
for lib in boost flann lz4; do
  DEP_LIBS+=("-L${RV_INSTALL_DIR}/${lib}/lib" "-Wl,-rpath-link=${RV_INSTALL_DIR}/${lib}/lib")
done

# 与 e2e build_profile.py 的 app_compile_flags 保持一致；zvl256b 是必需的，缺失会导致
# PointCloud 的 Eigen 对齐不一致并在运行时 malloc 崩溃。
FLAGS=(
  -std=c++17 -O3 -g
  -march=rv64gcv_zvl256b -mabi=lp64d -fPIC
  -mrvv-vector-bits=zvl
  -DEIGEN_RISCV64_USE_RVV10 -DEIGEN_RISCV64_DEFAULT_LMUL=2
  -DPCL_NO_PRECOMPILE -DPCL_SILENCE_MALLOC_WARNING=1
)
[ -n "${RVV_DEFINE}" ] && FLAGS+=("${RVV_DEFINE}")

# 链接 PCL profile 库。registration 的模板路径是 header-only，因此不需要 libpcl_registration。
PCL_LIBS=(
  -L"${PROFILE_INSTALL}/lib" -Wl,-rpath-link="${PROFILE_INSTALL}/lib"
  -lpcl_features -lpcl_filters -lpcl_search -lpcl_kdtree
  -lpcl_sample_consensus -lpcl_common
)
LIBS=(-lflann_cpp -llz4 -lboost_system -lboost_filesystem -lpthread -lm)

INCLUDES=("-I${APP_DIR}/include" -I"${PROFILE_INSTALL}/include/pcl-1.15")
CC="${CROSS_COMPILE}g++"
: "${SCAN_ODOMETRY_DEV_BUILD_ROOT:?必须设置 SCAN_ODOMETRY_DEV_BUILD_ROOT，且指向新的独占构建根}"
DEV_BUILD_ROOT="${SCAN_ODOMETRY_DEV_BUILD_ROOT}"
case "${DEV_BUILD_ROOT}" in
  /*) ;;
  *) echo "[dev] SCAN_ODOMETRY_DEV_BUILD_ROOT 必须是绝对路径: ${DEV_BUILD_ROOT}" >&2; exit 2 ;;
esac
if [ -e "${DEV_BUILD_ROOT}" ] || [ -L "${DEV_BUILD_ROOT}" ]; then
  echo "[dev] 拒绝使用已存在的开发构建根: ${DEV_BUILD_ROOT}" >&2
  exit 2
fi
BUILD_PARENT="$(dirname "${DEV_BUILD_ROOT}")"
[ -d "${BUILD_PARENT}" ] || {
  echo "[dev] 开发构建根的父目录不存在: ${BUILD_PARENT}" >&2
  exit 2
}
mkdir "${DEV_BUILD_ROOT}"
BUILD_DIR="${DEV_BUILD_ROOT}/${SIDE}"
mkdir "${BUILD_DIR}"

# 测试源来自 app.yaml 的 app_test_source 语义；本脚本不再构建独立应用 binary。
mapfile -t TEST_SOURCES < <(find "${APP_DIR}/tests" -maxdepth 1 -name 'test_*.cpp' | sort)
mapfile -t IMPLEMENTATION_SOURCES < <(
  find "${APP_DIR}/src" -maxdepth 1 -name '*.cpp' ! -name 'main.cpp' | sort
)
[ "${#TEST_SOURCES[@]}" -gt 0 ] || { echo "[dev] ${APP_DIR}/tests 下没有 test_*.cpp" >&2; exit 1; }
[ "${#IMPLEMENTATION_SOURCES[@]}" -gt 0 ] || {
  echo "[dev] ${APP_DIR}/src 下没有 main.cpp 之外的实现源" >&2
  exit 1
}
TEST_BINARY="${BUILD_DIR}/${APP_ID}_test"
GTEST_INC="-I${RV_INSTALL_DIR}/gtest/include"
echo "[dev] side=${SIDE} app=${APP_ID} C++ --test 回归"
echo "[dev] 说明：developer_preview，不构成正式证据"
"${CC}" "${FLAGS[@]}" "${INCLUDES[@]}" "${SRC_INCLUDES[@]}" "${DEP_INCLUDES[@]}" \
  ${GTEST_INC} "${TEST_SOURCES[@]}" "${IMPLEMENTATION_SOURCES[@]}" \
  "${PCL_LIBS[@]}" "${DEP_LIBS[@]}" \
  -L"${RV_INSTALL_DIR}/gtest/lib" -Wl,-rpath-link="${RV_INSTALL_DIR}/gtest/lib" \
  -lgtest -lgtest_main "${LIBS[@]}" -o "${TEST_BINARY}"
echo "[dev] 测试构建完成: ${TEST_BINARY}"

SYSROOT="$("${CROSS_COMPILE}gcc" -print-sysroot)"
LIBPATH="${PROFILE_INSTALL}/lib:${RV_INSTALL_DIR}/boost/lib:${RV_INSTALL_DIR}/flann/lib:${RV_INSTALL_DIR}/lz4/lib"
echo "[dev] QEMU 运行 C++ 单元测试 (vlen=256) ..."
env LD_LIBRARY_PATH="${LIBPATH}:${RV_INSTALL_DIR}/gtest/lib" "${QEMU}" -L "${SYSROOT}" \
  -cpu rv64,v=true,vlen=256,elen=64 "${TEST_BINARY}"
