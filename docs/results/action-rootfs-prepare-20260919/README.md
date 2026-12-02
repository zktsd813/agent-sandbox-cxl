# 동작별 rootfs 준비와 TrEnv overlay 조작 비용

준비 요청의 중앙값은 0.6115 [계산] ms, 별도 overlay 조작의 중앙값은 0.0247 [계산] ms였다. 두 실행기는 서로 다른 구간을 잰다.

| 원시 측정 구간 | 집계한 행 | 서로 다른 action | 중앙값(ms) |
|---|---|---|---|
| donor에서 target 준비 | 810 [계산] | 27 [계산] | 0.6115 [계산] |
| overlay unmount와 bind 합계 | 837 [계산] | 27 [계산] | 0.0247 [계산] |

`fs_l_cost.py`는 donor를 target으로 바꿀 때의 준비 시간 `prepare_ms`를 남긴다 [실측]. warmup이 아니며 `status=completed`인 행을 썼다. `run_validated`는 warmup에만 기록되어 본 측정의 기능 검증 여부는 각 행에서 확인할 수 없다. `trenv_overlay_cost.go`가 기록한 `total_ns`는 overlay 조작 한 번의 총시간이다 [실측]. overlay 표에는 warmup 표시가 없어 모든 행을 포함했다.

## 원자료와 재계산

bud05 `/home/ijkim/rootfs-cost-27actions/runs/20260919T180440Z`에 `fs_l_runner.jsonl`, `trenv_overlay.csv`와 probe 원자료 `fs_l_bpf.csv`를 보존한다. 다음 코드는 저장된 표만 읽는다.

~~~bash
cd /home/ijkim/rootfs-cost-27actions/runs/20260919T180440Z
python3 - <<'PY'
from statistics import median
from pathlib import Path
import json, csv

with Path('fs_l_runner.jsonl').open() as stream:
    records = [json.loads(l) for l in stream if l.strip()]
valid = [r for r in records if not r.get('warmup', True) and r['status'] == 'completed']
with Path('trenv_overlay.csv').open(newline='') as stream:
    overlay = list(csv.DictReader(stream))
print(len(valid), len(set(r['action'] for r in valid)), round(median(r['prepare_ms'] for r in valid), 4))
print(len(overlay), len(set(r['action'] for r in overlay)),
      round(median(int(r['total_ns']) for r in overlay) / 1e6, 4))
PY
~~~
