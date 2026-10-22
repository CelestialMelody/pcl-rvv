# LiDAR E2E 构建、测试、QEMU 和板卡入口。
SHELL := /bin/bash
.SHELLFLAGS := -o pipefail -c
MAKEFLAGS += --no-print-directory

E2E_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
TEST_RVV_ROOT := $(abspath $(E2E_ROOT)/..)
PYTHON ?= python3
APP_ID ?=
BOARD_GOALS := prepare_board_deploy \
	board_preflight deploy_board run_board_quick fetch_board_logs \
	board board_run board_run_fresh board_deploy board_result board_benchmark \
	board_clean
HOST_ONLY_GOALS := check_python_deps check_config test_python check_release require_app_id prepare_synthetic_smoke status help build_pcl $(BOARD_GOALS)
PROFILE_GOALS := validate_build_profiles build_baseline build_rvv qemu_smoke build_pcl
PROFILE_SELECTED := $(filter $(PROFILE_GOALS),$(MAKECMDGOALS))
NON_HOST_GOALS := $(filter-out $(HOST_ONLY_GOALS) $(PROFILE_GOALS),$(MAKECMDGOALS))

APP_REQUIRED_GOALS := build_baseline build_rvv qemu_smoke test_cpp test_cpp_cross_build build_pipeline_cross \
	prepare_synthetic_smoke run_synthetic_smoke_local $(BOARD_GOALS)
APP_REQUIRED_SELECTED := $(filter $(APP_REQUIRED_GOALS),$(MAKECMDGOALS))
GROUNDCLUSTER_ONLY_GOALS := prepare_synthetic_smoke run_synthetic_smoke_local \
	test_cpp test_cpp_cross_build build_pipeline_cross
GROUNDCLUSTER_ONLY_SELECTED := $(filter $(GROUNDCLUSTER_ONLY_GOALS),$(MAKECMDGOALS))

ifneq ($(strip $(APP_REQUIRED_SELECTED)),)
ifeq ($(strip $(APP_ID)),)
$(error [config] APP_ID is required for application build, QEMU, and board targets)
endif
ifeq ($(wildcard $(E2E_ROOT)/apps/$(APP_ID)/app.yaml),)
$(error [config] APP_ID is not registered: $(APP_ID))
endif
ifneq ($(strip $(GROUNDCLUSTER_ONLY_SELECTED)),)
ifneq ($(APP_ID),lidar_ground_cluster)
$(error [config] $(GROUNDCLUSTER_ONLY_SELECTED) supports only APP_ID=lidar_ground_cluster)
endif
endif
endif

ifneq ($(strip $(PROFILE_SELECTED)),)
ifneq ($(strip $(NON_HOST_GOALS)),)
$(error Profile-build targets and direct cross-build targets must run in separate make invocations)
endif
endif

# 共享配置提供跨 topic 基础值，E2E 专用配置随后覆盖；命令行变量优先级最高。
SHARED_CONFIG ?= $(TEST_RVV_ROOT)/config.mk
E2E_CONFIG ?= $(E2E_ROOT)/config.mk
-include $(SHARED_CONFIG)
-include $(E2E_CONFIG)
TEST_RVV_LOCAL_CONFIG_LOADED := 1

PCL_SRC_DIR ?= $(abspath $(E2E_ROOT)/../..)
RV_INSTALL_DIR ?= $(abspath $(PCL_SRC_DIR)/../riscv)
CROSS_COMPILE ?= riscv64-unknown-linux-gnu-
QEMU_RISCV64 ?= qemu-riscv64
PROFILE_BUILD_ROOT ?= $(E2E_ROOT)/build/profiles
# Which PCL profiles `build_pcl` builds; names match config/builds/<name>.yaml.
PROFILE_NAMES ?= baseline rvv
APP_BUILD_ROOT ?= $(E2E_ROOT)/build/apps
PROFILE_JOBS ?= 4
APP_BINARY_NAME = $(if $(strip $(APP_ID)),$(shell PYTHONPATH="$(E2E_ROOT)" $(PYTHON) -c 'from pathlib import Path; from runner.app_registry import load_app; print(load_app(Path("$(E2E_ROOT)"), "$(APP_ID)").binary_name)'),)
COMMAND_LOG_RUN_ID := $(shell date -u +%Y%m%dT%H%M%S%N)
EXPERIMENT ?= $(if $(filter lidar_ground_cluster,$(APP_ID)),apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml,)
QEMU_SUMMARY ?= $(E2E_ROOT)/log/qemu/qemu-smoke-$(COMMAND_LOG_RUN_ID).json
TEST_CPP_LOG_ROOT ?= $(E2E_ROOT)/log/qemu/test-cpp-$(COMMAND_LOG_RUN_ID)
QEMU_SMOKE_LOG_ROOT ?= $(E2E_ROOT)/log/qemu/qemu-smoke-workflow-$(COMMAND_LOG_RUN_ID)
RELEASE_LOG_ROOT ?= $(E2E_ROOT)/log/release/check-release-$(COMMAND_LOG_RUN_ID)
RUN_LOGGED_PROGRESS = PCL_E2E_OUTPUT_FORMAT=human $(PYTHON) scripts/run_logged_progress.py
BOARD_SELECTED := $(filter $(BOARD_GOALS),$(MAKECMDGOALS))
ifneq ($(strip $(BOARD_SELECTED)),)
include $(E2E_ROOT)/board.mk
endif

.PHONY: check_python_deps check_config test_python check_release require_app_id status help $(BOARD_GOALS)

require_app_id:
	@test -n "$(APP_ID)" || \
		(echo "[config] APP_ID is required for application build, QEMU, and board targets" >&2; exit 2)

check_python_deps:
	@$(PYTHON) -c 'import importlib.metadata as m; print("PyYAML", m.version("PyYAML")); print("jsonschema", m.version("jsonschema"))'

check_config:
	@set -e; missing_dirs=""; missing_tools=""; \
	for path in "$(PCL_SRC_DIR)" "$(RV_INSTALL_DIR)" "$(PCL_INSTALL_ROOT)/lib" \
		"$(RV_INSTALL_DIR)/boost" "$(RV_INSTALL_DIR)/eigen-rvv" \
		"$(RV_INSTALL_DIR)/gtest" "$(RV_INSTALL_DIR)/flann" \
		"$(RV_INSTALL_DIR)/lz4" "$(RV_INSTALL_DIR)/hdf5" \
		"$(RV_INSTALL_DIR)/zlib" "$(RV_INSTALL_DIR)/libpng"; do \
		if [ ! -d "$$path" ]; then missing_dirs="$$missing_dirs $$path"; fi; \
	done; \
	for tool in "$(CROSS_COMPILE)gcc" "$(CROSS_COMPILE)g++" \
		"$(CROSS_COMPILE)objdump" "$(QEMU_RISCV64)"; do \
		if ! command -v "$$tool" >/dev/null 2>&1; then missing_tools="$$missing_tools $$tool"; fi; \
	done; \
	if [ -n "$$missing_dirs" ]; then \
		echo "[config] missing directories:$$missing_dirs. Configure local paths via $(E2E_CONFIG)." >&2; exit 1; \
	fi; \
	if [ -n "$$missing_tools" ]; then \
		echo "[config] CROSS_COMPILE/QEMU command(s) unavailable:$$missing_tools. CROSS_COMPILE must be a tool-name prefix ending with a hyphen." >&2; exit 1; \
	fi; \
	echo "[OK]   config: cross-build and QEMU prerequisites passed$(if $(V),, (V=1 prints resolved paths))"; \
	if [ -n "$(V)" ]; then \
		echo "       PCL_SRC_DIR=$(PCL_SRC_DIR)"; \
		echo "       RV_INSTALL_DIR=$(RV_INSTALL_DIR)"; \
		echo "       PCL_INSTALL_ROOT=$(PCL_INSTALL_ROOT)"; \
		echo "       CROSS_COMPILE=$(CROSS_COMPILE)"; \
		echo "       QEMU_RISCV64=$(QEMU_RISCV64)"; \
	fi

# 默认输出摘要、跳过原因，并在交互终端显示单行进度条；TEST_PYTHON_VERBOSE=1 可逐条打印测试名。
test_python:
	@$(PYTHON) scripts/run_python_tests.py $(if $(filter 1,$(TEST_PYTHON_VERBOSE)),-v,) && \
		echo "[PASS] Python contract suite passed" || \
		{ echo "[FAIL] Python contract suite failed" >&2; exit 1; }

check_release:
	@PCL_E2E_OUTPUT_FORMAT=human $(PYTHON) scripts/run_logged_progress.py \
		--activity "Checking" \
		--label "check release candidate" \
		--log "$(RELEASE_LOG_ROOT)/check-release.log" \
		--success-message "release candidate is clean" -- \
		 env PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/check_release.py

status:
	@echo "[status] workflows are available; see doc/results.zh.md for verified results and limitations"

help:
	@echo "Host validation:"
	@echo "  check_python_deps        show required Python dependency versions"
	@echo "  check_config             validate local cross-build directories"
	@echo "  test_python              run the Python contract suite"
	@echo "  prepare_synthetic_smoke  generate the deterministic five-frame fixture"
	@echo "  check_release            audit the Git-visible release candidate"
	@echo "  status                   show the current evidence documentation entry"
	@echo "  clean                    remove regenerable build/log output (keeps PCL profiles)"
	@echo "  clean-runs               remove app builds, deployments and local collections (DRY_RUN=1)"
	@echo "  clean-profiles           remove PCL profile installs and board evidence"
	@echo "Cross-build and QEMU:"
	@echo "  Application targets require APP_ID=<registered-app-id>"
	@echo "  build_pcl                build and install the PCL profiles (baseline, rvv)"
	@echo "  build_{baseline,rvv}"
	@echo "  test_cpp                 run C++ contracts under QEMU"
	@echo "  qemu_smoke               verify paired baseline/RVV correctness evidence"
	@echo "Target board:"
	@echo "  board                   show board target roles; does not connect"
	@echo "  board_deploy            create and transfer a new runtime deployment"
	@echo "  board_run               reuse an exact deployment for quick correctness"
	@echo "  board_run_fresh         build, deploy, and run correctness"
	@echo "  board_result            show an existing correctness collection"
	@echo "  board_benchmark         measure explicit PCL RVV on an existing deployment"
	@echo "  prepare_board_deploy     assemble the minimal correctness runtime tree"
	@echo "  board_preflight          verify SSH connection and exact deployment path"
	@echo "  deploy_board             transfer the minimal runtime tree"
	@echo "  run_board_quick          execute correctness on both sides"
	@echo "  fetch_board_logs         retrieve this run's stdout/stderr/status"
	@echo "Python CLI: PYTHONPATH=. python3 -m runner.cli run-one|compare"
	@echo "Documentation: README.zh.md and doc/benchmark.zh.md"

ifneq ($(strip $(NON_HOST_GOALS)),)

# 构建、QEMU 和板卡入口统一通过公共环境层与主题规则接入。
TOPIC := lidar-e2e
MODULE := app
# 应用专属源码、头文件与测试路径来自 apps/<APP_ID>/app.yaml 描述符；共享构建器、
# runner 与证据工具通过同一个描述符解析，不再固定应用名或根级 src/include。
APP_DIR := $(E2E_ROOT)/apps/$(APP_ID)
APP_SRC_DIR := $(APP_DIR)/src
APP_INCLUDE_DIR := $(APP_DIR)/include
PIPELINE_SRCS := $(APP_SRC_DIR)/pcd_adapter.cpp $(APP_SRC_DIR)/semantickitti_adapter.cpp \
	$(APP_SRC_DIR)/pipeline.cpp $(APP_SRC_DIR)/metrics.cpp $(APP_SRC_DIR)/serialization.cpp
PIPELINE_HEADERS := $(wildcard $(APP_INCLUDE_DIR)/lidar_ground_cluster/*.h) \
	$(wildcard $(APP_INCLUDE_DIR)/impl/*.hpp)
SRCS_TEST := $(APP_DIR)/tests/test_pipeline.cpp $(PIPELINE_SRCS)
SRCS_BENCH :=
TARGET_TEST := test_lidar_ground_cluster
TARGET_APP := lidar_ground_cluster
TARGET_APP_BIN = $(BUILD_DIR)/$(ARCH)/$(TARGET_APP)
INCLUDES = -I$(APP_INCLUDE_DIR) \
	-I$(PCL_SOURCE_ROOT)/common/include \
	-I$(PCL_SOURCE_ROOT)/filters/include \
	-I$(PCL_SOURCE_ROOT)/sample_consensus/include \
	-I$(PCL_SOURCE_ROOT)/search/include \
	-I$(PCL_SOURCE_ROOT)/segmentation/include \
	-I$(PCL_SOURCE_ROOT)/kdtree/include \
	-I$(PCL_INSTALL_ROOT)/include/pcl-1.15 \
	-I$(EIGEN_ROOT)/include/eigen3 \
	-I$(BOOST_ROOT)/include \
	-I$(GTEST_ROOT)/include \
	-I$(FLANN_ROOT)/include \
	-I$(LZ4_ROOT)/include
LIBS_TEST := -lpcl_segmentation -lpcl_search -lpcl_kdtree -lpcl_filters \
	-lpcl_sample_consensus -lpcl_common -lflann_cpp -llz4 \
	-lboost_filesystem -lboost_iostreams -lboost_json -lboost_system \
	-lgtest -lgtest_main -lpthread -lm
LIBS_APP := -lpcl_segmentation -lpcl_search -lpcl_kdtree -lpcl_filters \
	-lpcl_sample_consensus -lpcl_common -lflann_cpp -llz4 \
	-lboost_filesystem -lboost_iostreams -lboost_json -lboost_system -lpthread -lm
# 显式接入环境层；rvv-topic.mk 还会复用同一片段中的通用构建规则。
include $(TEST_RVV_ROOT)/mk/rvv-env.mk
# rvv-topic.mk 的通用 clean 是 `rm -rf $(CLEAN_TARGETS)`，研究期默认删掉整个 build/ 与
# log/。在这里那会连 PCL profile install（一次 20 分钟以上的构建）和板卡证据一起删掉，所以
# 把目标收窄到可再生的产物；删除 profile 与 board 证据改用显式的 clean-profiles。
CLEAN_TARGETS := build/riscv build/quality-presence-contract.jsonl \
	log/qemu log/board-workflow
include $(TEST_RVV_ROOT)/mk/rvv-topic.mk

endif

.PHONY: test_cpp test_cpp_cross_build build_pipeline_cross \
	prepare_synthetic_smoke run_synthetic_smoke_local clean-profiles clean-runs

# PCL profile install 与板卡证据都是一次性、不可再生的：删它们必须是显式动作。
clean-profiles:
	rm -rf build/profiles log/board
	@echo "[OK]   removed build/profiles and log/board"

# Everything a rerun of the board guide refuses to reuse, except the PCL profile:
# the application build trees, the deployed runtime trees, and the local
# collections. Profiles stay because rebuilding them costs ~20 minutes.
# The remote deployment is a separate target: it lives on the board, not here.
CLEAN_RUN_TARGETS := build/apps build/board-deploy tmp/e2e/runs log/board log/board-workflow
# Guard: an entry must be a plain relative path. Anything absolute or starting with
# ".." is refused, so a mistyped override cannot point the delete outside the checkout.
CLEAN_RUN_BAD := $(strip $(foreach path,$(CLEAN_RUN_TARGETS),\
  $(if $(or $(filter /%,$(path)),$(findstring ..,$(path))),$(path))))
clean-runs:
	@test -z "$(strip $(CLEAN_RUN_BAD))" || \
	  (echo '[clean-runs] refusing unsafe path(s): $(CLEAN_RUN_BAD)' >&2; exit 2)
	$(if $(DRY_RUN),@echo "[INFO] clean   runs: would remove $(CLEAN_RUN_TARGETS)",\
	  @rm -rf -- $(CLEAN_RUN_TARGETS) && echo "[OK]   clean   runs: removed $(CLEAN_RUN_TARGETS)")

$(TARGET_TEST_BIN): $(PIPELINE_HEADERS)

$(TARGET_APP_BIN): $(APP_SRC_DIR)/main.cpp $(PIPELINE_SRCS) $(PIPELINE_HEADERS) | $(BUILD_DIR)/$(ARCH)
	@echo "[BUILD] Compiling lidar pipeline ($(ARCH), USE_PCL_RVV10=$(USE_PCL_RVV10))..."
	$(CXX) $(CXXFLAGS) $(APP_SRC_DIR)/main.cpp $(PIPELINE_SRCS) $(LDFLAGS) $(EXTRA_LDFLAGS) $(LIBS_APP) -o $@

# 交叉构建 target 本身不运行。test_cpp 执行单构建 QEMU 正确性检查；
# baseline/RVV 双构建身份由 profile 目标和 qemu_smoke 验证。
test_cpp_cross_build: clean_test $(TARGET_TEST_BIN)

build_pipeline_cross: $(TARGET_APP_BIN)

# 当前环境使用单个 RISC-V 构建在 QEMU 下执行 C++ 正确性合同；
# 这与 qemu_smoke 的独立 baseline/RVV 双构建门禁职责不同。
test_cpp: prepare_synthetic_smoke | $(BUILD_DIR)/$(ARCH)
	@rm -f "$(TARGET_TEST_BIN)"
	@$(RUN_LOGGED_PROGRESS) --phase build --label "C++ contracts" \
		--activity "Building" \
		--log "$(TEST_CPP_LOG_ROOT)/compile.log" \
		--success-message "compiled" -- \
		$(CXX) $(CXXFLAGS) $(SRCS_TEST) $(LDFLAGS) $(EXTRA_LDFLAGS) $(LIBS_TEST) -o $(TARGET_TEST_BIN)
	@$(RUN_LOGGED_PROGRESS) --phase qemu --label "C++ contracts" \
		--activity "Running" \
		--log "$(TEST_CPP_LOG_ROOT)/run.log" \
		--success-message "passed under QEMU" -- \
		bash -o pipefail -c '$(RUN_CMD) ./$(TARGET_TEST_BIN)'
	@PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. $(PYTHON) -c 'from pathlib import Path; from runner.correctness import check_quality_presence_contract; check_quality_presence_contract(Path("build/quality-presence-contract.jsonl"))'
	@echo "[PASS] qemu    C++ contracts: quality serialization -> Python parser presence contract"

SMOKE_ROOT ?= data/generated/synthetic-v1
SMOKE_EXPERIMENT ?= apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml
SMOKE_TIMING_MODE ?= correctness

prepare_synthetic_smoke:
	@if [ ! -f "$(SMOKE_ROOT)/frame_manifest.json" ]; then \
		if [ -e "$(SMOKE_ROOT)" ]; then \
			echo "[fixture] $(SMOKE_ROOT) exists without frame_manifest.json; refusing partial input." >&2; \
			exit 2; \
		fi; \
		PCL_E2E_OUTPUT_FORMAT=human $(PYTHON) scripts/run_logged_progress.py \
			--activity "Generating" \
			--label "generate synthetic smoke data" \
			--log "$(E2E_ROOT)/log/data/generate-synthetic-smoke-$(COMMAND_LOG_RUN_ID).log" \
			--success-message "generated 5-frame synthetic smoke data" -- \
			$(PYTHON) scripts/generate_synthetic.py --seed 20260904 --profile smoke --output "$(SMOKE_ROOT)"; \
	else \
		echo "[OK]   synthetic smoke data already present at $(SMOKE_ROOT)"; \
	fi

# 保留实施计划冻结的 target 名，但输出显式标记 qemu-backed；C++ 仍逐帧只接收
# 已展开参数，YAML/manifest 的读取只发生在 host 侧这段窄 smoke 编排中。
run_synthetic_smoke_local: prepare_synthetic_smoke
	@$(MAKE) --no-print-directory build_pipeline_cross 1>&2
	@echo "[QEMU correctness/log-shape only] run_synthetic_smoke_local is qemu-backed on this host" >&2
	@$(PYTHON) -c 'import json,yaml; from pathlib import Path; e=yaml.safe_load(Path("$(SMOKE_EXPERIMENT)").read_text()); a=e["algorithm"]; m=json.loads(Path("$(SMOKE_ROOT)/frame_manifest.json").read_text()); [print(f["pcd"],f["truth"],f["frame_id"],f["source_sha256"],a["roi"]["min_x"],a["roi"]["max_x"],a["roi"]["min_y"],a["roi"]["max_y"],a["roi"]["min_z"],a["roi"]["max_z"],a["voxel_grid"]["leaf_size"],a["sac"]["distance_threshold"],a["sac"]["max_iterations"],a["clustering"]["tolerance"],a["clustering"]["min_size"],a["clustering"]["max_size"],sep="\t") for f in m["frames"]]' | \
	while IFS=$$'\t' read -r pcd truth frame sha min_x max_x min_y max_y min_z max_z leaf sac_dist sac_iter cluster_tol cluster_min cluster_max; do \
		$(RUN_CMD) ./$(TARGET_APP_BIN) \
			--pcd "$(SMOKE_ROOT)/$$pcd" --truth "$(SMOKE_ROOT)/$$truth" \
			--dataset-id synthetic-v1 --frame-id "$$frame" --source-sha256 "$$sha" \
			--adapter synthetic_pcd \
			--truth-semantic required --truth-instance required \
			--roi-min-x "$$min_x" --roi-max-x "$$max_x" \
			--roi-min-y "$$min_y" --roi-max-y "$$max_y" \
			--roi-min-z "$$min_z" --roi-max-z "$$max_z" \
			--leaf-size "$$leaf" --sac-model plane --sac-method ransac \
			--sac-distance-threshold "$$sac_dist" --sac-max-iterations "$$sac_iter" \
			--sac-seed-policy pcl_fixed_12345 --cluster-tolerance "$$cluster_tol" \
			--cluster-min-size "$$cluster_min" --cluster-max-size "$$cluster_max" \
			--timing-mode "$(SMOKE_TIMING_MODE)" || exit $$?; \
	done

ifneq ($(strip $(PROFILE_SELECTED)),)

.PHONY: validate_build_profiles build_baseline build_rvv qemu_smoke build_pcl

validate_build_profiles:
	@$(PYTHON) scripts/build_profile.py validate --config-dir config/builds \
	  $(if $(V),,--quiet)

# 一次性构建并安装 PCL baseline/RVV profile，路径全部取自 config.mk（PCL_SRC_DIR、
# RV_INSTALL_DIR、CROSS_COMPILE、PROFILE_BUILD_ROOT）。已有 profile 目录不会被覆盖：
# 需要重建时先换一个 PROFILE_BUILD_ROOT。
build_pcl: validate_build_profiles
	@for profile in $(PROFILE_NAMES); do \
	  $(PYTHON) scripts/build_layers.py build-pcl \
	    --profile "config/builds/$$profile.yaml" \
	    --profile-root "$(PROFILE_BUILD_ROOT)" \
	    --source-root "$(PCL_SRC_DIR)" \
	    --dependency-root "$(RV_INSTALL_DIR)" \
	    --compiler-prefix "$(CROSS_COMPILE)" \
	    --jobs "$(PROFILE_JOBS)" || exit $$?; \
	done

define build_profile_target
build_$(1): require_app_id validate_build_profiles
	@$(PYTHON) scripts/build_layers.py build-app \
		--profile config/builds/$(2).yaml \
		--profile-root "$(PROFILE_BUILD_ROOT)" --app-root "$(APP_BUILD_ROOT)" \
		--app-id "$(APP_ID)" --dependency-root "$(RV_INSTALL_DIR)" \
		--compiler-prefix "$(CROSS_COMPILE)"
endef

$(eval $(call build_profile_target,baseline,baseline))
$(eval $(call build_profile_target,rvv,rvv))
# QEMU smoke uses only the binaries created by the immediately preceding build targets.
qemu_smoke: require_app_id
	@test -n "$(EXPERIMENT)" || (echo "[config] set EXPERIMENT for APP_ID=$(APP_ID)" >&2; exit 2)
	@$(MAKE) --no-print-directory \
		$(if $(filter lidar_ground_cluster,$(APP_ID)),prepare_synthetic_smoke,) build_baseline build_rvv \
		APP_ID="$(APP_ID)"
	@PCL_E2E_QEMU_COMMAND="$(QEMU_RISCV64)" \
		PCL_E2E_OUTPUT_FORMAT=human $(PYTHON) scripts/run_logged_progress.py \
		--activity "Running" \
		--label "run paired QEMU correctness" \
		--log "$(QEMU_SMOKE_LOG_ROOT)/qemu-smoke.log" \
		--success-message "paired QEMU correctness passed; summary=$(notdir $(QEMU_SUMMARY))" -- \
		$(PYTHON) scripts/build_profile.py qemu-smoke --experiment "$(EXPERIMENT)" \
		--output-root "$(PROFILE_BUILD_ROOT)" --app-root "$(APP_BUILD_ROOT)" \
		--app-id "$(APP_ID)" --dependency-root "$(RV_INSTALL_DIR)" \
		--compiler-prefix "$(CROSS_COMPILE)" --qemu "$(QEMU_RISCV64)" \
		--summary "$(QEMU_SUMMARY)"

endif
