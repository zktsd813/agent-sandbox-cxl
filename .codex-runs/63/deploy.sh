#!/usr/bin/env bash
# Send the release and reuse sparse ext4 images already available on bud04.
set -euo pipefail
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/63}
peer=/Serverless/agent-sandbox-cxl/wt48/63/bundle
remote='nice -n 19 numactl --cpunodebind=1 --membind=1'
ssh -T -o BatchMode=yes bud04 "$remote mkdir -p $peer"
rsync -a --exclude='*.ext4' --rsync-path="$remote rsync" "$D/bundle/" "bud04:$peer/"
missing=$(mktemp "$D/peer-images.XXXXXXXX")
trap 'rm -f -- "$missing"' EXIT
ssh -T -o BatchMode=yes bud04 "$remote python3 -B - $peer" > "$missing" <<'PY'
import json
from pathlib import Path
import sys
dest = Path(sys.argv[1])
store = Path('/Serverless/agent-sandbox-cxl')
for name in json.loads((dest/'bundle-manifests.json').read_text())['images']:
    target = dest/name
    if target.is_file():
        continue
    candidates = [store/f'metal{version}'/'bundle'/name for version in (62,60,59,57,53,51)]
    source = next((p for p in candidates if p.is_file()), None)
    if source:
        target.unlink(missing_ok=True)
        target.symlink_to(source.resolve())
    else:
        print(name)
PY
if [[ -s $missing ]]; then
    rsync -aLS --files-from="$missing" --rsync-path="$remote rsync" "$D/bundle/" "bud04:$peer/"
fi
