# 板卡私有值只由 config.mk 或当前环境提供；公共规则不保存也不输出这些值。
BOARD_USER ?= $(PCL_RVV_BOARD_USER)
BOARD_HOST ?= $(PCL_RVV_BOARD_HOST)
BOARD_REMOTE_PATH ?= $(PCL_RVV_BOARD_REMOTE_PATH)
BOARD_EXISTING_DEPLOYMENT_PATH ?=
BOARD_SSH_TIMEOUT ?= 10
BOARD_SSH_OPTS = -o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o NumberOfPasswordPrompts=0 -o StrictHostKeyChecking=yes -o ConnectTimeout=$(BOARD_SSH_TIMEOUT)
BOARD_SSH = ssh $(BOARD_SSH_OPTS)
BOARD_RSYNC_SSH = ssh $(BOARD_SSH_OPTS)
BOARD_RSYNC ?= rsync
BOARD_OUTPUT_ROOT ?= $(E2E_ROOT)/log/board/$(APP_ID)
BOARD_COLLECTION_ID ?= board-$(shell date -u +%Y%m%dT%H%M%SZ)
BOARD_QUICK_COLLECTION_ID = $(BOARD_COLLECTION_ID)-correctness
BOARD_CPU_LIST ?= 1
BOARD_QUICK_RUNNER ?= $(E2E_ROOT)/scripts/run_board_quick.sh
BOARD_EXPECTED_FRAMES ?=
APP_BINARY ?= $(APP_BINARY_NAME)

BOARD_DEPLOY_PATH ?= $(E2E_ROOT)/build/board-deploy/$(APP_ID)
BOARD_DEPLOYMENT_PATH ?= $(BOARD_DEPLOY_PATH)/$(BOARD_COLLECTION_ID)
BOARD_DEPLOY_FILE_LIST ?= $(BOARD_DEPLOYMENT_PATH)/deployment-files.list
BOARD_EXISTING_DEPLOYMENT_ROOT ?=
BOARD_EXPERIMENT ?= $(if $(filter lidar_ground_cluster,$(APP_ID)),$(E2E_ROOT)/apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml,)
BOARD_REMOTE_DEPLOYMENT_PATH ?= $(BOARD_REMOTE_PATH)/$(APP_ID)/$(BOARD_COLLECTION_ID)
BOARD_REMOTE_APP_PATH ?= $(BOARD_REMOTE_PATH)/$(APP_ID)
BOARD_ACTIVE_DEPLOYMENT_PATH ?= $(BOARD_REMOTE_DEPLOYMENT_PATH)
BOARD_PREFLIGHT_REQUIRE_EXISTING ?= 0
BOARD_PREFLIGHT_REQUIRE_ABSENT ?= 0
BOARD_PREFLIGHT_EXISTING_ARG = $(if $(filter 1,$(BOARD_PREFLIGHT_REQUIRE_EXISTING)),--require-existing,)
BOARD_PREFLIGHT_ABSENT_ARG = $(if $(filter 1,$(BOARD_PREFLIGHT_REQUIRE_ABSENT)),--require-absent,)
BOARD_WORKFLOW_LOG_ROOT ?= $(E2E_ROOT)/log/board-workflow/$(APP_ID)/$(BOARD_COLLECTION_ID)
BOARD_LOCAL_COLLECTION_ROOT = $(BOARD_OUTPUT_ROOT)/$(BOARD_COLLECTION_ID)
BOARD_LOCAL_QUICK_ROOT = $(BOARD_LOCAL_COLLECTION_ROOT)/$(BOARD_QUICK_COLLECTION_ID)
BOARD_DEPLOYMENT_ID ?=
ifeq ($(origin BOARD_BENCHMARK_ID),undefined)
BOARD_BENCHMARK_ID := benchmark-$(shell date -u +%Y%m%dT%H%M%S%N)
endif
BOARD_BENCHMARK_PAIRS ?= 10
BOARD_BENCHMARK_WARMUPS ?= 3
# Report language: English by default, `BOARD_REPORT_LANG=zh` for the Chinese version.
BOARD_REPORT_LANG ?= en
RUN_BOARD_LOGGED = PCL_E2E_OUTPUT_FORMAT=human $(PYTHON) scripts/run_logged_progress.py --no-record-command

.PHONY: require_board_collection_id prepare_board_deploy \
	board_preflight deploy_board run_board_quick fetch_board_logs \
	board board_run board_run_fresh board_deploy board_result board_benchmark \
	board_clean

require_board_collection_id:
	@PYTHONPATH="$(E2E_ROOT)" $(PYTHON) "$(E2E_ROOT)/scripts/validate_board_collection_id.py" \
		"$(BOARD_COLLECTION_ID)"

define prepare_board_deployment
	@test -n "$(BOARD_EXPERIMENT)" || (echo '[config] BOARD_EXPERIMENT is required' >&2; exit 2)
	@$(PCL_E2E_COMMON_ENV) PYTHONPATH="$(E2E_ROOT)" $(PYTHON) "$(E2E_ROOT)/scripts/generate_evidence_manifest.py" prepare-deployment \
		--e2e-root "$(E2E_ROOT)" --experiment "$(BOARD_EXPERIMENT)" \
		--profile-root "$(PROFILE_BUILD_ROOT)" --dependency-root "$(RV_INSTALL_DIR)" \
		--app-root "$(APP_BUILD_ROOT)" --app-id "$(APP_ID)" \
		--compiler-prefix "$(CROSS_COMPILE)" --output "$(BOARD_DEPLOYMENT_PATH)" \
		--quick-runner "$(BOARD_QUICK_RUNNER)"
endef

prepare_board_deploy: require_app_id
	$(prepare_board_deployment)

board_preflight: require_app_id
	@test -n "$(BOARD_USER)" || (echo '[config] PCL_RVV_BOARD_USER is required' >&2; exit 4)
	@test -n "$(BOARD_HOST)" || (echo '[config] PCL_RVV_BOARD_HOST is required' >&2; exit 4)
	@test -n "$(BOARD_ACTIVE_DEPLOYMENT_PATH)" || (echo '[config] an exact board deployment path is required' >&2; exit 4)
	@if test "$(BOARD_PREFLIGHT_REQUIRE_ABSENT)" = 1; then \
		test -n "$(BOARD_REMOTE_PATH)" || \
			(echo '[config] PCL_RVV_BOARD_REMOTE_PATH is required for deployment' >&2; exit 4); \
	fi
	@PYTHONPATH="$(E2E_ROOT)" $(PYTHON) "$(E2E_ROOT)/scripts/board_preflight.py" \
		--user "$(BOARD_USER)" --host "$(BOARD_HOST)" \
		--deployment-path "$(BOARD_ACTIVE_DEPLOYMENT_PATH)" \
		--ssh-command '$(BOARD_SSH)' \
		$(BOARD_PREFLIGHT_EXISTING_ARG) $(BOARD_PREFLIGHT_ABSENT_ARG)

deploy_board: prepare_board_deploy board_preflight
	@test -n "$(BOARD_REMOTE_PATH)" || (echo '[config] PCL_RVV_BOARD_REMOTE_PATH is required for deployment' >&2; exit 4)
	@$(BOARD_SSH) $(BOARD_USER)@$(BOARD_HOST) "mkdir -p '$(BOARD_REMOTE_APP_PATH)' && mkdir '$(BOARD_ACTIVE_DEPLOYMENT_PATH)'" 2>/dev/null || \
		{ cause=$$?; printf '{"category":"external_command_failure","cause_exit_code":%s,"exit_code":5,"message":"remote deployment directory creation failed","status":"error"}\n' "$$cause" >&2; exit 5; }
	@$(BOARD_RSYNC) -e "$(BOARD_RSYNC_SSH)" --archive \
		--files-from="$(BOARD_DEPLOY_FILE_LIST)" "$(BOARD_DEPLOYMENT_PATH)/" \
		"$(BOARD_USER)@$(BOARD_HOST):$(BOARD_ACTIVE_DEPLOYMENT_PATH)/" 2>/dev/null || \
		{ cause=$$?; printf '{"category":"external_command_failure","cause_exit_code":%s,"exit_code":5,"message":"deployment transfer failed","status":"error"}\n' "$$cause" >&2; exit 5; }
	@echo "[OK]   remote deployment created for collection $(BOARD_COLLECTION_ID)"

# User-facing deployment entry: prepare and transfer a new runtime tree only.
board_deploy: require_app_id require_board_collection_id
	@$(RUN_BOARD_LOGGED) --phase deploy --activity "Deploying" --label "runtime tree" \
		--log "$(BOARD_WORKFLOW_LOG_ROOT)/deploy.log" \
		--success-message "runtime deployment completed" -- \
		$(MAKE) --no-print-directory deploy_board \
		BOARD_COLLECTION_ID="$(BOARD_COLLECTION_ID)" \
		BOARD_ACTIVE_DEPLOYMENT_PATH="$(BOARD_REMOTE_DEPLOYMENT_PATH)" \
		BOARD_PREFLIGHT_REQUIRE_ABSENT=1

run_board_quick: board_preflight
	@$(BOARD_SSH) $(BOARD_USER)@$(BOARD_HOST) "cd '$(BOARD_ACTIVE_DEPLOYMENT_PATH)' && bash -s -- --order-table order.tsv --output-root output --collection-id '$(BOARD_QUICK_COLLECTION_ID)' --baseline-binary bin/baseline/$(APP_BINARY) --candidate-binary bin/candidate/$(APP_BINARY) --baseline-library-path lib/baseline --candidate-library-path lib/candidate --cpu-list '$(BOARD_CPU_LIST)' --timeout-seconds 120 --mode correctness" < "$(BOARD_QUICK_RUNNER)" 2>/dev/null || \
		{ cause=$$?; printf '{"category":"external_command_failure","cause_exit_code":%s,"exit_code":5,"message":"board runtime command failed","status":"error"}\n' "$$cause" >&2; exit 5; }

fetch_board_logs: board_preflight
	@set -e; mkdir -p "$(BOARD_OUTPUT_ROOT)"; \
		staging=$$(mktemp -d "$(BOARD_OUTPUT_ROOT)/.$(BOARD_COLLECTION_ID).fetch-XXXXXX"); \
		trap 'rm -rf "$$staging"' EXIT; \
		mkdir "$$staging/$(BOARD_QUICK_COLLECTION_ID)"; \
		$(BOARD_RSYNC) -e "$(BOARD_RSYNC_SSH)" --archive \
			"$(BOARD_USER)@$(BOARD_HOST):$(BOARD_ACTIVE_DEPLOYMENT_PATH)/output/$(BOARD_QUICK_COLLECTION_ID)/" \
			"$$staging/$(BOARD_QUICK_COLLECTION_ID)/" 2>/dev/null || \
			{ cause=$$?; printf '{"category":"external_command_failure","cause_exit_code":%s,"exit_code":5,"message":"board log transfer failed","status":"error"}\n' "$$cause" >&2; exit 5; }; \
		$(PYTHON) scripts/generate_evidence_manifest.py publish-directory \
			--staging "$$staging" --output "$(BOARD_LOCAL_COLLECTION_ROOT)"; \
		trap - EXIT

board:
	@echo "board_run reuses an existing exact deployment; board_run_fresh builds/deploys when needed"
	@echo "board_deploy creates a runtime deployment"
	@echo "board_clean removes one deployment from the board so board_run_fresh can recreate it"

# `board_run_fresh` requires the remote deployment path to be absent, so a rerun of
# the same collection id needs an explicit removal. The path is derived from the
# collection id and must stay under PCL_RVV_BOARD_REMOTE_PATH; an empty or relative
# value is refused rather than expanded into something else.
board_clean: require_app_id require_board_collection_id
	@test -n "$(BOARD_REMOTE_PATH)" || \
		(echo '[config] PCL_RVV_BOARD_REMOTE_PATH is required' >&2; exit 4)
	@case "$(BOARD_REMOTE_PATH)" in /*) ;; *) \
		(echo '[config] PCL_RVV_BOARD_REMOTE_PATH must be absolute, got: $(BOARD_REMOTE_PATH)' >&2; exit 4);; esac
	@case "$(BOARD_REMOTE_DEPLOYMENT_PATH)" in \
		"$(BOARD_REMOTE_PATH)/$(APP_ID)/"*) ;; *) \
		(echo '[board] refusing a path outside $(BOARD_REMOTE_PATH)/$(APP_ID)' >&2; exit 2);; esac
	@$(if $(DRY_RUN),\
		echo "[INFO] board   clean: would remove $(BOARD_REMOTE_DEPLOYMENT_PATH)",\
		$(BOARD_SSH) $(BOARD_USER)@$(BOARD_HOST) \
			"test -d $(BOARD_REMOTE_DEPLOYMENT_PATH) || exit 0; \
			 rm -rf -- $(BOARD_REMOTE_DEPLOYMENT_PATH)" && \
		echo "[OK]   board   clean: removed $(BOARD_REMOTE_DEPLOYMENT_PATH)")

# 已有部署运行不会创建或覆盖远端目录，调用者必须给出准确路径。
define run_board_correctness_collection
	@set +e; \
		$(RUN_BOARD_LOGGED) --phase run --activity "Running" --label "board correctness" \
			--log "$(BOARD_WORKFLOW_LOG_ROOT)/correctness.log" \
			--success-message "board execution completed" -- \
			$(MAKE) --no-print-directory run_board_quick \
				BOARD_COLLECTION_ID="$(BOARD_COLLECTION_ID)" \
				BOARD_ACTIVE_DEPLOYMENT_PATH="$(1)" \
				BOARD_PREFLIGHT_REQUIRE_EXISTING=1; run_rc=$$?; \
		$(RUN_BOARD_LOGGED) --phase fetch --activity "Fetching" --label "board correctness logs" \
			--log "$(BOARD_WORKFLOW_LOG_ROOT)/fetch-correctness.log" \
			--success-message "board logs fetched" -- \
			$(MAKE) --no-print-directory fetch_board_logs \
				BOARD_COLLECTION_ID="$(BOARD_COLLECTION_ID)" \
				BOARD_ACTIVE_DEPLOYMENT_PATH="$(1)" \
				BOARD_PREFLIGHT_REQUIRE_EXISTING=1; fetch_rc=$$?; \
		compare_rc=0; \
		if test $$fetch_rc -eq 0; then \
			PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(E2E_ROOT)" $(PYTHON) -m runner.correctness board-collection \
				--collection-root "$(BOARD_LOCAL_QUICK_ROOT)" \
				--deployment-root "$(2)" --app-id "$(APP_ID)"; compare_rc=$$?; \
		fi; \
		if test $$run_rc -ne 0; then exit $$run_rc; \
		elif test $$fetch_rc -ne 0; then exit $$fetch_rc; \
		else exit $$compare_rc; fi
endef

board_run: require_app_id require_board_collection_id
	@test -n "$(BOARD_EXISTING_DEPLOYMENT_PATH)" || \
		(echo '[config] BOARD_EXISTING_DEPLOYMENT_PATH is required for board_run' >&2; exit 4)
	@test -n "$(BOARD_EXISTING_DEPLOYMENT_ROOT)" || \
		(echo '[config] BOARD_EXISTING_DEPLOYMENT_ROOT is required for host comparison' >&2; exit 4)
	@test -f "$(BOARD_EXISTING_DEPLOYMENT_ROOT)/order.tsv" && \
		test -f "$(BOARD_EXISTING_DEPLOYMENT_ROOT)/correctness-thresholds.yaml" || \
		(echo '[config] local deployment order/thresholds are missing' >&2; exit 4)
	@test ! -e "$(BOARD_LOCAL_COLLECTION_ROOT)" && test ! -L "$(BOARD_LOCAL_COLLECTION_ROOT)" || \
		(echo '[board] local collection already exists; choose a new BOARD_COLLECTION_ID' >&2; exit 2)
	$(call run_board_correctness_collection,$(BOARD_EXISTING_DEPLOYMENT_PATH),$(BOARD_EXISTING_DEPLOYMENT_ROOT))

# Fresh user-facing runtime path: ensure the two main profiles exist, deploy a
# new runtime tree, then execute and compare the same correctness collection.
board_run_fresh: require_app_id require_board_collection_id
	@test ! -e "$(BOARD_LOCAL_COLLECTION_ROOT)" && test ! -L "$(BOARD_LOCAL_COLLECTION_ROOT)" || \
		(echo '[board] local collection already exists; choose a new BOARD_COLLECTION_ID' >&2; exit 2)
	@$(MAKE) --no-print-directory build_baseline build_rvv APP_ID="$(APP_ID)"
	@$(MAKE) --no-print-directory board_deploy \
		APP_ID="$(APP_ID)" BOARD_COLLECTION_ID="$(BOARD_COLLECTION_ID)"
	$(call run_board_correctness_collection,$(BOARD_REMOTE_DEPLOYMENT_PATH),$(BOARD_DEPLOYMENT_PATH))

# 只读取既有报告；路径由应用与 collection ID 精确推导，不寻找“最新”目录。
board_result: require_app_id require_board_collection_id
	@$(PYTHON) scripts/show_board_result.py \
		"$(BOARD_LOCAL_QUICK_ROOT)/correctness-report.jsonl"

# 一次有界测量使用已通过正确性的准确部署，不编译或替换二进制。
board_benchmark: require_app_id
	@test -n "$(BOARD_DEPLOYMENT_ID)" || \
		(echo '[config] BOARD_DEPLOYMENT_ID is required' >&2; exit 2)
	@$(PYTHON) scripts/validate_board_collection_id.py "$(BOARD_DEPLOYMENT_ID)"
	@$(PYTHON) scripts/validate_board_collection_id.py "$(BOARD_BENCHMARK_ID)"
	@$(MAKE) --no-print-directory board_preflight \
		APP_ID="$(APP_ID)" \
		BOARD_ACTIVE_DEPLOYMENT_PATH="$(BOARD_REMOTE_PATH)/$(APP_ID)/$(BOARD_DEPLOYMENT_ID)" \
		BOARD_PREFLIGHT_REQUIRE_EXISTING=1
	@PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(E2E_ROOT)" $(PYTHON) scripts/board_benchmark.py \
		--app-id "$(APP_ID)" --deployment-id "$(BOARD_DEPLOYMENT_ID)" \
		--benchmark-id "$(BOARD_BENCHMARK_ID)" \
		--local-deployment "$(BOARD_DEPLOY_PATH)/$(BOARD_DEPLOYMENT_ID)" \
		--local-output "$(BOARD_OUTPUT_ROOT)/$(BOARD_BENCHMARK_ID)" \
		--remote-deployment "$(BOARD_REMOTE_PATH)/$(APP_ID)/$(BOARD_DEPLOYMENT_ID)" \
		--user "$(BOARD_USER)" --host "$(BOARD_HOST)" \
		--binary-name "$(APP_BINARY)" --ssh-command '$(BOARD_SSH)' \
		--rsync "$(BOARD_RSYNC)" --cpu-list "$(BOARD_CPU_LIST)" \
		--pairs "$(BOARD_BENCHMARK_PAIRS)" --warmups "$(BOARD_BENCHMARK_WARMUPS)" \
		--lang "$(BOARD_REPORT_LANG)"
