#!/usr/bin/env bash
set -u

order_table=
output_root=
collection_id=
baseline_binary=
candidate_binary=
baseline_library_path=
candidate_library_path=
cpu_list=
timeout_seconds=120
mode=correctness

while (($#)); do
  (($# >= 2)) || { echo "missing value for option: $1" >&2; exit 2; }
  case "$1" in
    --order-table) order_table=$2; shift 2;;
    --output-root) output_root=$2; shift 2;;
    --collection-id) collection_id=$2; shift 2;;
    --baseline-binary) baseline_binary=$2; shift 2;;
    --candidate-binary) candidate_binary=$2; shift 2;;
    --baseline-library-path) baseline_library_path=$2; shift 2;;
    --candidate-library-path) candidate_library_path=$2; shift 2;;
    --cpu-list) cpu_list=$2; shift 2;;
    --timeout-seconds) timeout_seconds=$2; shift 2;;
    --mode) mode=$2; shift 2;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done

[[ -n "$order_table" && -n "$output_root" && -n "$collection_id" &&
   -n "$baseline_binary" && -n "$candidate_binary" &&
   -n "$baseline_library_path" && -n "$candidate_library_path" ]] || {
  echo "missing required quick runner argument" >&2
  exit 2
}
[[ "$mode" == correctness ]] || { echo "quick runner only supports correctness" >&2; exit 2; }
[[ "$collection_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || { echo "invalid collection id" >&2; exit 2; }
[[ "$timeout_seconds" =~ ^[0-9]+$ && "$timeout_seconds" -ge 1 ]] || {
  echo "timeout must be a positive integer" >&2
  exit 2
}
if [[ -n "$cpu_list" && ! "$cpu_list" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]]; then
  echo "invalid CPU list" >&2
  exit 2
fi
[[ -f "$order_table" && -x "$baseline_binary" && -x "$candidate_binary" ]] || {
  echo "order table or binary missing" >&2
  exit 2
}

mkdir -p "$output_root" || exit 2
collection_dir="$output_root/$collection_id"
if ! mkdir "$collection_dir"; then
  echo "collection already exists; refusing overwrite: $collection_dir" >&2
  exit 2
fi
mkdir "$collection_dir/runs" || exit 2
status_file="$collection_dir/run-status.tsv"
printf 'dataset_id\tcase\tframe_id\tside\trun_id\texit_code\tcause_exit_code\ttimed_out\tstdout_path\tstderr_path\n' > "$status_file"

run_count=0
failed=0
while IFS=$'\t' read -r dataset case_name frame pair _sequence side run_id args_file; do
  [[ "$dataset" == dataset_id ]] && continue
  [[ "$pair" == 0 ]] || continue
  case "$side" in
    baseline) binary=$baseline_binary; library_path=$baseline_library_path;;
    candidate) binary=$candidate_binary; library_path=$candidate_library_path;;
    *) echo "unknown side: $side" >&2; failed=1; continue;;
  esac

  app_args=()
  if [[ -n "$args_file" ]]; then
    [[ -f "$args_file" ]] || { echo "args file missing: $args_file" >&2; failed=1; continue; }
    mapfile -d '' -t app_args < "$args_file"
  fi
  run_dir="$collection_dir/runs/$run_id"
  mkdir "$run_dir" || { failed=1; continue; }
  stdout_file="$run_dir/stdout.jsonl"
  stderr_file="$run_dir/stderr.log"
  loader="$library_path/ld-linux-riscv64-lp64d.so.1"
  launcher=("$binary")
  if [[ -x "$loader" ]]; then
    launcher=("$loader" --library-path "$library_path" "$binary")
  fi

  if [[ -n "$cpu_list" ]]; then
    timeout --signal=TERM --kill-after=2s "$timeout_seconds" \
      taskset -c "$cpu_list" env LD_LIBRARY_PATH="$library_path" \
      "${launcher[@]}" "${app_args[@]}" --timing-mode correctness \
      >"$stdout_file" 2>"$stderr_file"
  else
    timeout --signal=TERM --kill-after=2s "$timeout_seconds" \
      env LD_LIBRARY_PATH="$library_path" "${launcher[@]}" \
      "${app_args[@]}" --timing-mode correctness >"$stdout_file" 2>"$stderr_file"
  fi
  rc=$?
  timed_out=false
  [[ $rc -eq 124 || $rc -eq 137 ]] && timed_out=true
  project_exit_code=0
  [[ $rc -eq 0 ]] || project_exit_code=5
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$dataset" "$case_name" "$frame" "$side" "$run_id" "$project_exit_code" "$rc" "$timed_out" \
    "runs/$run_id/stdout.jsonl" "runs/$run_id/stderr.log" >> "$status_file"
  ((run_count+=1))
  if [[ $rc -ne 0 ]]; then
    echo "run failed: run_id=$run_id side=$side cause_exit_code=$rc timed_out=$timed_out" >&2
    failed=1
  fi
done < "$order_table"

((run_count > 0)) || { echo "no pair-0 runs found" >&2; exit 2; }
((failed == 0)) || exit 5
exit 0
