# 메모리 계층 재생 파일럿의 명령 기록

파일럿의 guest 명령표 21개 [계산]에서 명령별 wall time 1129개 [계산]를 확인했다. `complete` 표식이 있는 실행과 중간에 끝난 실행을 구분했다. 작업과 메모리 배치가 서로 다른 파일럿이므로 묶음별 중앙값만 제시한다.

| 실행 묶음 | 명령표 | 완료 표식 | 명령 행 | 명령 wall time 중앙값(ms) |
|---|---|---|---|---|
| `runs/pilot-noprecache` | 9 [계산] | 9 [계산] | 703 [계산] | 4.594 [계산] |
| `runs/pilot-unverified-kvm` | 2 [계산] | 2 [계산] | 79 [계산] | 5.663 [계산] |
| `runs/pv40-pilot` | 4 [계산] | 4 [계산] | 164 [계산] | 10.405 [계산] |
| `runs/pv40pc-pilot` | 2 [계산] | 2 [계산] | 62 [계산] | 4.954 [계산] |
| `runs/pv41mf-pilot` | 2 [계산] | 2 [계산] | 62 [계산] | 7.211 [계산] |
| `smoke` | 2 [계산] | 2 [계산] | 59 [계산] | 3.789 [계산] |

입력은 guest가 남긴 `out/cmds.tsv`다 [실측]. `tier.py`가 읽는 순서대로 인덱스가 있는 행에서 다섯 번째 열 `wall_ns`를 밀리초로 바꿨다. 실행 완료 표식은 같은 `out`의 `complete`다. 최종 실험과 비교하려면 [계층 배치 결과](../tier-ratio-20261124/README.md)와 [PV demote 캠페인](../pv-demote-20261125/campaign/README.md)의 조건을 사용한다.

## 보존 자료와 재계산

bud05 `/home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio/.local` 아래 표의 묶음을 보존한다. 각 반복의 `result.json`, `out/cmds.tsv`, `out/layout.txt`와 sampler 원자료를 함께 남긴다.

~~~bash
cd /home/ijkim/agent-sandbox-cxl-latest/experiments/tier-ratio/.local
python3 - <<'PY'
from pathlib import Path
from statistics import median
import csv

def read_group(group):
    tables = sorted(group.rglob('out/cmds.tsv'))
    times = []
    marked = 0
    for p in tables:
        marked += (p.parent / 'complete').is_file()
        with p.open(newline='') as stream:
            for row in csv.reader(stream, delimiter='\t'):
                if len(row) >= 5 and row[0].isdigit() and row[4].isdigit():
                    times.append(int(row[4]) / 1e6)
    return len(tables), marked, len(times), round(median(times), 3) if times else None

for name in ['runs/pilot-noprecache', 'runs/pilot-unverified-kvm', 'runs/pv40-pilot', 'runs/pv40pc-pilot', 'runs/pv41mf-pilot', 'smoke']:
    print(name, *read_group(Path(name)))
PY
~~~
