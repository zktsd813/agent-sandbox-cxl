#!/usr/bin/env bash
# Root operator only: all hardware operations are opt-in through this script.
# Usage: bench.sh /dev/daxN.0 RESERVED_OFFSET NEW_OUTPUT_DIR
set -euo pipefail
if (( $# != 3 )); then
    echo 'usage: bench.sh /dev/daxN.0 RESERVED_OFFSET NEW_OUTPUT_DIR' >&2
    exit 2
fi
bench_dir=$(cd -- "$(dirname -- "$0")" && pwd)
dax=$1
offset=$2
out=$3
[[ $dax =~ ^/dev/dax[0-9]+\.0$ && $offset =~ ^[0-9]+$ ]] || exit 2
[[ -x $bench_dir/dsa-bench ]] || { echo 'build dsa-bench first' >&2; exit 2; }
mkdir -- "$out" # Refuse an existing run directory.
out=$(cd -- "$out" && pwd)
state=$out/dsa0-state.json
cleanup() {
    if [[ -e $state ]]; then
        python3 "$bench_dir/configure.py" reset --state-file "$state" >> "$out/reset.jsonl"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
run=(nice -n 19 taskset -c 24-31 numactl --membind=0 "$bench_dir/dsa-bench")
repeat=${REPEAT:-3}
dram=${DRAM:-anon}
# Byte validation and timed throughput can be collected separately.
verify=()
if [[ ${VERIFY:-0} == 1 ]]; then verify=(--verify); fi
common=(--dax "$dax" --offset "$offset" --repeat "$repeat" --dram "$dram")
for engines in 1 4; do
    for wqs in 1 4; do
        python3 "$bench_dir/configure.py" setup --wqs "$wqs" --engines "$engines" \
            --size 32 --priority 10 --bof 1 --state-file "$state" > "$out/setup-e$engines-w$wqs.json"
        queues=()
        for ((q=0;q<wqs;q++)); do queues+=(--wq "/dev/dsa/wq0.$q"); done
        for chunks in 1 16 128 512; do
            for direction in d2c c2d d2d; do
                for cc in 0 1; do
                    for bof in 0 1; do
                        "${run[@]}" "${common[@]}" "${queues[@]}" "${verify[@]}" --op memmove \
                            --chunks "$chunks" --direction "$direction" --cc "$cc" --bof "$bof" >> "$out/bench.jsonl"
                        for batch in 2 16 128 512 1024; do
                            "${run[@]}" "${common[@]}" "${queues[@]}" "${verify[@]}" --op batch \
                                --chunks "$chunks" --direction "$direction" --cc "$cc" --bof "$bof" \
                                --batch "$batch" >> "$out/bench.jsonl"
                        done
                    done
                done
                # flush targets CXL in either CXL direction, DRAM for d2d.
                for cache in cold warm dirty; do
                    "${run[@]}" "${common[@]}" "${queues[@]}" "${verify[@]}" --op flush \
                        --chunks "$chunks" --direction "$direction" --flush invalidate \
                        --cache-state "$cache" >> "$out/bench.jsonl"
                done
            done
        done
        cleanup
    done
done
# CPU baselines do not need a configured DSA device.
for chunks in 1 16 128 512; do
    for direction in d2c c2d d2d; do
        for op in memcpy nt clwb clflushopt; do
            "${run[@]}" "${common[@]}" "${verify[@]}" --op "$op" --chunks "$chunks" \
                --direction "$direction" >> "$out/bench.jsonl"
        done
        "${run[@]}" "${common[@]}" "${verify[@]}" --op nt --threads 4 --chunks "$chunks" \
            --direction "$direction" >> "$out/bench.jsonl"
        for op in clwb clflushopt; do
            for cache in warm dirty; do
                "${run[@]}" "${common[@]}" "${verify[@]}" --op "$op" --cache-state "$cache" \
                    --chunks "$chunks" --direction "$direction" >> "$out/bench.jsonl"
            done
        done
    done
done
