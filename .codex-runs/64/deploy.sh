#!/usr/bin/env bash
# bud04 already has the coding images in the 63 bundle.
set -euo pipefail
D=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/64}
peer=/Serverless/agent-sandbox-cxl/wt48/64/bundle
prior=/Serverless/agent-sandbox-cxl/wt48/63/bundle
remote='nice -n 19 numactl --cpunodebind=1 --membind=1'
ssh -T -o BatchMode=yes bud04 "$remote mkdir -p $peer"
rsync -a --exclude='*.ext4' --exclude='__pycache__' --rsync-path="$remote rsync" "$D/bundle/" "bud04:$peer/"
ssh -T -o BatchMode=yes bud04 "$remote python3 -B - $peer $prior" <<'PY'
import json
from pathlib import Path
import sys

dest, prior = map(Path, sys.argv[1:])
for name in json.loads((dest/'bundle-manifests.json').read_text())['images']:
    target = dest/name
    if not target.is_file():
        target.unlink(missing_ok=True)
        target.symlink_to((prior/name).resolve(strict=True))
PY
