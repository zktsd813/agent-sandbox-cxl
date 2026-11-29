#!/usr/bin/env bash
# Run by Claude in its operator session. Destinations belong to the run 56 release.
set -euo pipefail
d=/Serverless/agent-sandbox-cxl/wt48/56
peer=/Serverless/agent-sandbox-cxl/metal56/bundle
previous=${E2_PEER_BASE_BUNDLE:-/Serverless/agent-sandbox-cxl/metal53/bundle}
remote='nice -n 19 numactl --cpunodebind=1 --membind=1'
mkdir -p "$d"
listing=$(mktemp "$d/deploy-XXXXXXXX")
missing=$(mktemp "$d/deploy-missing-XXXXXXXX")
trap 'rm -f "$listing" "$missing"' EXIT
find "$d/bundle" -maxdepth 1 -name '*.ext4' -printf '%f\n' > "$listing"
read -r -d '' reuse <<'PY' || true
from pathlib import Path
import sys
dest,base=map(Path,sys.argv[1:])
dest.mkdir(parents=True,exist_ok=True)
for name in sys.stdin.read().splitlines():
    target=dest/name
    if target.exists(): continue
    source=base/name
    if source.is_file(): target.symlink_to(source.resolve())
    else: print(name)
PY
printf -v command '%q ' python3 -B -c "$reuse" "$peer" "$previous"
ssh -T -o BatchMode=yes bud04 "$remote $command" < "$listing" > "$missing"
rsync -a --exclude='*.ext4' --exclude='__pycache__' --exclude='SHA256SUMS' \
    --rsync-path="$remote rsync" "$d/bundle/" "bud04:$peer/"
if [[ -s $missing ]]; then
    rsync -aLS --files-from="$missing" --rsync-path="$remote rsync" "$d/bundle/" "bud04:$peer/"
fi
