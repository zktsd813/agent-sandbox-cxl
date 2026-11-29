#!/usr/bin/env bash
# Transfer only missing image bytes. Reuse verified images from existing bundles in a private peer directory.
set -euo pipefail
d=${E2_BUILD_ROOT:-/Serverless/agent-sandbox-cxl/wt48/51}
b=$d/bundle
run=51
if [[ $d =~ ^/Serverless/agent-sandbox-cxl/wt48/([0-9]+)(/|$) ]]; then run=${BASH_REMATCH[1]}; fi
peer=${E2_PEER_BUNDLE:-/Serverless/agent-sandbox-cxl/metal$run/bundle}
old=/Serverless/agent-sandbox-cxl/metal48/bundle
[[ $peer =~ ^/Serverless/agent-sandbox-cxl/metal[0-9]+/bundle$ && $peer != "$old" ]]
[[ -s $b/SHA256SUMS && -s $b/bundle-manifests.json ]]
mode=${1:-install}
[[ $mode == install || $mode == --dry-run ]]
tmp=$(mktemp "$d/deploy.XXXXXXXX")
trap 'rm -f -- "$tmp" "$tmp.py" "$tmp.sums"' EXIT
awk '$2 ~ /\.ext4$/ {print}' "$b/SHA256SUMS" > "$tmp.sums"
cat > "$tmp.py" <<'PY'
import hashlib, os, re, sys
from collections import defaultdict
from pathlib import Path

dest,old=map(Path,sys.argv[1:3])
install=sys.argv[3]=='install'
if install: dest.mkdir(exist_ok=True,parents=True)
known=defaultdict(list)
for sums in old.parents[1].glob('metal*/bundle/SHA256SUMS'):
    for entry in sums.read_text().splitlines():
        sha,rel=entry.split(maxsplit=1); rel=Path(rel)
        if not rel.is_absolute() and '..' not in rel.parts and rel.suffix in ('.ext4','.raw'):
            known[sha].append(sums.parent/rel)
for line in sys.stdin:
    sha,rel=line.split()
    name=Path(rel).name
    if not re.fullmatch(r'[\w.-]+\.ext4',name): raise ValueError(rel)
    target=dest/name
    source=(Path('/Serverless/agent-sandbox-cxl/tb2/images')/name[:-5]/'rootfs.ext4'
            if name.startswith('tb2-') else Path('/Serverless/agent-sandbox-cxl/core-trace/images')/name.removeprefix('ct__')[:-5]/'rootfs.ext4')
    for file in dict.fromkeys([target,old/name,source,*known[sha]]):
        if not file.is_file(): continue
        h=hashlib.sha256()
        with file.open('rb') as stream:
            for block in iter(lambda:stream.read(4<<20),b''): h.update(block)
        if h.hexdigest()!=sha: continue
        if install and file!=target:
            new=target.with_suffix('.link-'+str(os.getpid()))
            new.symlink_to(file.resolve())
            os.replace(new,target)
        print('reuse '+str(file),file=sys.stderr)
        break
    else: print(name)
PY
# Pass checksums as data, never interpolate them into the remote shell.
remote="nice -n 19 taskset -c ${E2_DEPLOY_CPUS:-8-15} numactl --membind=0"
[[ ${E2_DEPLOY_CPUS:-8-15} =~ ^[0-9,-]+$ ]]
printf -v command '%q ' python3 -B -c "$(cat "$tmp.py")" "$peer" "$old" "$mode"
ssh -T -o BatchMode=yes bud04 "$remote $command" < "$tmp.sums" > "$tmp"
printf 'Images to transfer (%s)\n' "$(wc -l < "$tmp")"
cat "$tmp"
[[ $mode == install ]] || exit 0
rsync -a --exclude='*.ext4' --exclude='__pycache__' --rsync-path="$remote rsync" "$b/" "bud04:$peer/"
if [[ -s $tmp ]]; then
    rsync -aLSz --compress-level=1 --ignore-times --files-from="$tmp" --rsync-path="$remote rsync" "$b/" "bud04:$peer/"
fi
ssh -T -o BatchMode=yes bud04 "cd '$peer' && $remote sha256sum --strict -c SHA256SUMS"
