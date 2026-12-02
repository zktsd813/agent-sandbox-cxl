# 혼합 trace에서 이동 방식별 simulator 출력

저장된 설정 1380개 [계산]에서 실행별 trace slowdown 중앙값을 다시 집계했다. 아래는 각 설정에 같은 가중치를 준 중앙값이다. 전체 trace를 한데 합친 분위수와 구분해서 읽어야 한다.

| 파일 | 이동 방식 | 설정 수 | 유효 중앙값 수 | 실행별 p50의 중앙값(배) | 이동 횟수 합 |
|---|---|---|---|---|---|
| `sim-h0.jsonl` | hand-off 10ms | 150 [계산] | 150 [계산] | 1.0208 [계산] | 363881 [계산] |
| `sim-h0.jsonl` | migration pre-copy | 150 [계산] | 150 [계산] | 1.0317 [계산] | 55281 [계산] |
| `sim-h0.jsonl` | none | 300 [계산] | 300 [계산] | 1.0217 [계산] | 0 [계산] |
| `sim-h1.jsonl` | hand-off 10ms | 150 [계산] | 150 [계산] | 1.0208 [계산] | 363636 [계산] |
| `sim-h1.jsonl` | migration pre-copy | 150 [계산] | 150 [계산] | 1.0317 [계산] | 55194 [계산] |
| `sim-h1.jsonl` | none | 300 [계산] | 300 [계산] | 1.0211 [계산] | 0 [계산] |
| `sim.jsonl` | hand-off 10ms | 45 [계산] | 45 [계산] | 1.0222 [계산] | 109288 [계산] |
| `sim.jsonl` | migration pre-copy | 45 [계산] | 45 [계산] | 1.0336 [계산] | 16396 [계산] |
| `sim.jsonl` | none | 90 [계산] | 90 [계산] | 1.0212 [계산] | 0 [계산] |

`fleet.py`가 각 설정과 seed에서 완료 trace의 slowdown p50, 정책이 일으킨 `moves`를 기록했다. 입력 파일은 시뮬레이션 결과다 [계산]. 표는 서로 다른 부하와 seed의 요약이므로 이동 방식의 인과 효과는 동일한 설정끼리 짝지어 비교해야 한다.

## 보존 자료와 재계산

bud05 `/Serverless/agent-sandbox-cxl/contention-local/mix`의 세 JSONL을 보존한다. 각 행에 노드 수, 코어 수, gap 배율, seed, 정책과 이동 비용이 들어 있다.

~~~bash
cd /Serverless/agent-sandbox-cxl/contention-local/mix
python3 - <<'PY'
from pathlib import Path
from collections import defaultdict
from statistics import median
import json

for p in sorted(Path('.').glob('sim*.jsonl')):
    groups = defaultdict(list)
    with p.open() as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                groups[row['mechanism']].append(row)
    for key, group in sorted(groups.items()):
        values = [r['trace_slowdown_p50'] for r in group if r.get('trace_slowdown_p50') is not None]
        print(p.name, key, len(group), len(values), round(median(values), 4),
              sum(r['moves'] for r in group), sep='|')
PY
~~~
