# AndroidWorld와 OSWorld 단기 재생에서 남은 부팅·화면 기록

단기 재생 7회 [계산]에서 VM 기록 10개 [계산]를 확인했다. 단계 기록 94개 [계산] 가운데 화면 바이트가 양수였던 기록은 94개 [계산]다. 작업 성공 여부는 별도 평가 항목이다.

| 실행 경로 | GPU 설정 | LP_NUM_THREADS | VM 기록 수 | 단계 수 | 화면이 있는 단계 수 | 부팅 중앙값(초) |
|---|---|---|---|---|---|---|
| `android/runs/smoke1` | swiftshader_indirect | 기본값 | 1 [계산] | 5 [계산] | 5 [계산] | 15.651 [계산] |
| `android/runs/smoke1-gpuoff` | off | 기본값 | 1 [계산] | 5 [계산] | 5 [계산] | 13.779 [계산] |
| `android/runs/smoke1-lp2` | off | 2 [실측] | 1 [계산] | 5 [계산] | 5 [계산] | 13.77 [계산] |
| `android/runs/smoke2` | off | 기본값 | 2 [계산] | 10 [계산] | 10 [계산] | 13.967 [계산] |
| `android/runs/smoke3` | off | 기본값 | 2 [계산] | 24 [계산] | 24 [계산] | 15.611 [계산] |
| `cua-speedrun/smoke/20261125-1vm` | desktop | 해당 없음 | 1 [계산] | 22 [계산] | 22 [계산] | 12.103 [계산] |
| `cua-speedrun/smoke/20261125-2vm` | desktop | 해당 없음 | 2 [계산] | 23 [계산] | 23 [계산] | 11.703 [계산] |

`android_vm.py`와 `desktop_fast.py`가 부팅을 기다린 시간은 각 VM의 `vms.jsonl`에 `boot_s`로 남는다 [실측]. 각 단계의 `shot_bytes`는 재생기가 받은 화면 크기다 [실측]. 같은 설정에서도 표본이 적어 순서와 초기 상태의 효과를 분리하기 어렵다. 장시간 부하 측정은 [bigvm 결과](../bigvm-20261125/README.md)에 있다.

## 원자료와 재계산

bud05 `/Serverless/agent-sandbox-cxl/bigvm` 아래 표의 경로마다 `run.json`, `vms.jsonl`, `steps.jsonl`을 보존한다. Android는 `episodes.jsonl`도 보존한다. 다음 코드는 저장된 기록으로 각 행을 다시 계산한다.

~~~bash
cd /Serverless/agent-sandbox-cxl/bigvm
python3 - <<'PY'
from pathlib import Path
from statistics import median
import json

def rows(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.strip()]

for pattern in ('android/runs/smoke*', 'cua-speedrun/smoke/*'):
    for run in sorted(Path('.').glob(pattern)):
        if not (run / 'vms.jsonl').is_file():
            continue
        cfg = json.loads((run / 'run.json').read_text())
        vms = rows(run / 'vms.jsonl')
        steps = rows(run / 'steps.jsonl')
        boot = [v['boot_s'] for v in vms if v.get('boot_s') is not None]
        screenshots = sum(s.get('shot_bytes', 0) > 0 for s in steps)
        print(run, cfg.get('gpu', 'desktop'), cfg.get('lp_threads'), len(vms),
              len(steps), screenshots, round(median(boot), 3) if boot else None)
PY
~~~
