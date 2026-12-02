#!/usr/bin/env bash
# Pilot (docs/agent-workload-plan.md, section 8 step 2): 3 SWE traces x DRAM (node 0) / CXL (node 2) x 3 repetitions.
# The order of the runs is shuffled in each repetition (seed = repetition). Finished runs are skipped on restart.
# NODES picks the memory nodes, EXTRA adds wlchar.py run options (e.g. EXTRA=--flush-llc).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
OUT=${OUT:-$HERE/.local/pilot-20261112}
TRACES=${TRACES:-"tokio-rs__axum-734 projectlombok__lombok-3215 rubocop__rubocop-13424"}
REPS=${REPS:-"1 2 3"}
NODES=${NODES:-"0 2"}
EXTRA=${EXTRA:-}
for rep in $REPS; do
  python3 -c "import random, sys; r = random.Random(int(sys.argv[1])); x = [(t, int(n)) for t in sys.argv[3:] for n in sys.argv[2].split()]; r.shuffle(x); print('\n'.join(f'{t} {n}' for t, n in x))" "$rep" "$NODES" $TRACES |
  while read -r t n; do
    d=$OUT/$t/n$n-r$rep
    [ -f "$d/idle.npz" ] && continue
    mkdir -p "$OUT/$t"
    echo "$(date +%T) start $t n$n r$rep"
    sudo -n python3 "$HERE/wlchar.py" run "$REPO/harness/trace-replay/data/native/$t.traj.json" --node "$n" --out "$d" $EXTRA > "$d.log" 2>&1 \
      || echo "$(date +%T) FAILED $t n$n r$rep (see $d.log)"
  done
done
echo "$(date +%T) done"
