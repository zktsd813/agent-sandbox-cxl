#!/usr/bin/env bash
# Copy the bundle to bud04. Images are reused by name from earlier bundles or the
# local image trees; only missing images are transferred. Nothing is hashed.
set -euo pipefail
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/51}
b=$d/bundle
run=51
if [[ $d =~ ^/Serverless/agent-sandbox-cxl/wt48/([0-9]+)(/|$) ]]; then run=${BASH_REMATCH[1]}; fi
peer=${E2_PEER_BUNDLE:-/Serverless/agent-sandbox-cxl/metal$run/bundle}
old=/Serverless/agent-sandbox-cxl/metal48/bundle
[[ $peer =~ ^/Serverless/agent-sandbox-cxl/metal[0-9]+/bundle$ && $peer != "$old" ]]
[[ -s $b/bundle-manifests.json ]]
mode=${1:-install}
[[ $mode == install || $mode == --dry-run ]]
tmp=$(mktemp "$d/deploy.XXXXXXXX")
trap 'rm -f -- "$tmp" "$tmp.names"' EXIT
python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["images"]))' "$b/bundle-manifests.json" > "$tmp.names"
read -r -d '' reuse <<'PY' || true
import os, re, sys
from pathlib import Path
dest,old=map(Path,sys.argv[1:3])
install=sys.argv[3]=='install'
if install: dest.mkdir(exist_ok=True,parents=True)
for rel in sys.stdin.read().split():
    name=Path(rel).name
    if not re.fullmatch(r'[\w.-]+\.ext4',name): raise ValueError(rel)
    target=dest/name
    if target.is_file(): continue
    source=(Path('/Serverless/agent-sandbox-cxl/tb2/images')/name[:-5]/'rootfs.ext4'
            if name.startswith('tb2-') else Path('/Serverless/agent-sandbox-cxl/core-trace/images')/name.removeprefix('ct__')[:-5]/'rootfs.ext4')
    found=next((f for f in (old/name,source,*old.parent.parent.glob('metal*/bundle/'+name)) if f.is_file()),None)
    if found is None:
        print(name); continue
    if install:
        new=target.with_suffix('.link-'+str(os.getpid()))
        new.symlink_to(found.resolve())
        os.replace(new,target)
PY
remote="nice -n 19 taskset -c ${E2_DEPLOY_CPUS:-8-15} numactl --membind=0"
[[ ${E2_DEPLOY_CPUS:-8-15} =~ ^[0-9,-]+$ ]]
printf -v command '%q ' python3 -B -c "$reuse" "$peer" "$old" "$mode"
ssh -T -o BatchMode=yes bud04 "$remote $command" < "$tmp.names" > "$tmp"
printf 'Images to transfer (%s)\n' "$(wc -l < "$tmp")"
cat "$tmp"
[[ $mode == install ]] || exit 0
rsync -a --exclude='*.ext4' --exclude='__pycache__' --exclude='SHA256SUMS' --rsync-path="$remote rsync" "$b/" "bud04:$peer/"
if [[ -s $tmp ]]; then
    rsync -aLS --files-from="$tmp" --rsync-path="$remote rsync" "$b/" "bud04:$peer/"
fi
