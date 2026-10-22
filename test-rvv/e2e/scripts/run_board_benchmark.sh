#!/usr/bin/env bash
# 在一个现有部署中完成预热和交替 A/B 配对；每次 stdout 原样保存。
set -u

order_table=
output_root=
collection_id=
baseline_binary=
candidate_binary=
baseline_library_path=
candidate_library_path=
cpu_list=
pairs=10
warmups=3
timeout_seconds=120

while (($#)); do
  (($# >= 2)) || { echo "missing value for option: $1" >&2; exit 2; }
  case "$1" in
    --order-table) order_table=$2;;
    --output-root) output_root=$2;;
    --collection-id) collection_id=$2;;
    --baseline-binary) baseline_binary=$2;;
    --candidate-binary) candidate_binary=$2;;
    --baseline-library-path) baseline_library_path=$2;;
    --candidate-library-path) candidate_library_path=$2;;
    --cpu-list) cpu_list=$2;;
    --pairs) pairs=$2;;
    --warmups) warmups=$2;;
    --timeout-seconds) timeout_seconds=$2;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
  shift 2
done

[[ -f "$order_table" && -x "$baseline_binary" && -x "$candidate_binary" &&
   -n "$output_root" && -n "$collection_id" &&
   -n "$baseline_library_path" && -n "$candidate_library_path" ]] || {
  echo "board benchmark requires an existing order table and both binaries" >&2; exit 2;
}
[[ "$collection_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || exit 2
[[ "$pairs" =~ ^[0-9]+$ && "$pairs" -ge 1 && "$pairs" -le 50 ]] || exit 2
[[ "$warmups" =~ ^[0-9]+$ && "$warmups" -le 20 ]] || exit 2
[[ "$timeout_seconds" =~ ^[0-9]+$ && "$timeout_seconds" -ge 1 ]] || exit 2
if [[ -n "$cpu_list" && ! "$cpu_list" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]]; then
  echo "invalid CPU list" >&2; exit 2
fi

mkdir -p "$output_root" || exit 2
collection_dir="$output_root/$collection_id"
mkdir "$collection_dir" || { echo "benchmark collection exists: $collection_dir" >&2; exit 2; }
mkdir "$collection_dir/runs" || exit 2
cp "$order_table" "$collection_dir/order.tsv" || exit 2
status_file="$collection_dir/run-status.tsv"
printf 'dataset_id\tcase\tframe_id\tside\tphase\tpair_index\trun_id\texit_code\ttimed_out\tstdout_path\tstderr_path\n' > "$status_file"

run_sample() {
  local dataset=$1 case_name=$2 frame=$3 side=$4 phase=$5 index=$6
  local binary library_path loader run_id run_dir rc timed_out
  if [[ "$side" == baseline ]]; then
    binary=$baseline_binary; library_path=$baseline_library_path
  else
    binary=$candidate_binary; library_path=$candidate_library_path
  fi
  run_id="${frame}-${phase}-${index}-${side}"
  run_dir="$collection_dir/runs/$run_id"
  mkdir "$run_dir" || return 2
  loader="$library_path/ld-linux-riscv64-lp64d.so.1"
  local -a launcher=("$binary")
  [[ ! -x "$loader" ]] || launcher=("$loader" --library-path "$library_path" "$binary")
  if [[ -n "$cpu_list" ]]; then
    timeout --signal=TERM --kill-after=2s "$timeout_seconds" \
      taskset -c "$cpu_list" env LD_LIBRARY_PATH="$library_path" \
      "${launcher[@]}" "${app_args[@]}" --timing-mode correctness \
      > "$run_dir/stdout.jsonl" 2> "$run_dir/stderr.log"
  else
    timeout --signal=TERM --kill-after=2s "$timeout_seconds" \
      env LD_LIBRARY_PATH="$library_path" "${launcher[@]}" \
      "${app_args[@]}" --timing-mode correctness \
      > "$run_dir/stdout.jsonl" 2> "$run_dir/stderr.log"
  fi
  rc=$?
  timed_out=false
  [[ $rc -ne 124 && $rc -ne 137 ]] || timed_out=true
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$dataset" "$case_name" "$frame" "$side" "$phase" "$index" "$run_id" "$rc" "$timed_out" \
    "runs/$run_id/stdout.jsonl" "runs/$run_id/stderr.log" >> "$status_file"
  if [[ $rc -ne 0 ]]; then
    echo "[FAIL] $run_id exit=$rc; see $run_dir/stderr.log" >&2
    return 5
  fi
}

frame_count=0
while IFS=$'\t' read -r dataset case_name frame pair _sequence side _run_id args_file; do
  [[ "$dataset" != dataset_id ]] || continue
  [[ "$pair" == 0 && "$side" == baseline ]] || continue
  [[ -f "$args_file" ]] || { echo "missing args: $args_file" >&2; exit 2; }
  app_args=()
  mapfile -d '' -t app_args < "$args_file"
  echo "[FRAME] $frame: $warmups warmups, $pairs paired runs"
  for ((index=1; index<=warmups; index++)); do
    run_sample "$dataset" "$case_name" "$frame" baseline warmup "$index" || exit $?
    run_sample "$dataset" "$case_name" "$frame" candidate warmup "$index" || exit $?
  done
  for ((index=1; index<=pairs; index++)); do
    if ((index % 2)); then sides=(baseline candidate); else sides=(candidate baseline); fi
    for side in "${sides[@]}"; do
      run_sample "$dataset" "$case_name" "$frame" "$side" measure "$index" || exit $?
    done
    echo "[RUN $index/$pairs] $frame ${sides[0]} -> ${sides[1]}"
  done
  ((frame_count+=1))
done < "$order_table"
((frame_count > 0)) || { echo "no frames in deployment order" >&2; exit 2; }
echo "[PASS] $frame_count frames measured; raw output: $collection_dir"
