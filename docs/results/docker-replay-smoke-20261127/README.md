# Docker 경합 재생의 점검 실행과 중단된 실행

6개 [계산] 실행의 원시 이벤트를 다시 읽었다. `command_start` 11803건 [계산] 중 `command_end`는 11764건 [계산]이다. 대기열 진입부터 종료까지 단계가 다르므로 세션별 시작·종료와 명령별 시작·종료를 따로 셌다.

| 실행 | 세션 대기열 | 시작 | 종료 이벤트 | 실패 이벤트 | 명령 시작 | 명령 종료 |
|---|---|---|---|---|---|---|
| `/Serverless/agent-sandbox-cxl/contention-local/real/runs-extreme/k120-ratio-aborted-1793931777` | 600 [계산] | 106 [계산] | 0 [계산] | 5 [계산] | 269 [계산] | 264 [계산] |
| `/Serverless/agent-sandbox-cxl/contention-local/real/runs-extreme/k150-shared-failed-1793913917` | 750 [계산] | 208 [계산] | 85 [계산] | 32 [계산] | 6958 [계산] | 6932 [계산] |
| `/Serverless/agent-sandbox-cxl/contention-local/real/runs-pools-grouped/move-0.06s-failed-1793859298` | 384 [계산] | 107 [계산] | 46 [계산] | 9 [계산] | 3683 [계산] | 3675 [계산] |
| `/Serverless/agent-sandbox-cxl/contention-local/real/runs-pools-smoke/move-0.06s` | 16 [계산] | 16 [계산] | 16 [계산] | 0 [계산] | 829 [계산] | 829 [계산] |
| `/Serverless/agent-sandbox-cxl/contention-local/real/smoke-cap1` | 2 [계산] | 2 [계산] | 2 [계산] | 0 [계산] | 64 [계산] | 64 [계산] |
| `/home/ijkim/agent-sandbox-cxl/harness/trace-replay/results/immediate-cxl-fixture-20261014` | 0 [계산] | 0 [계산] | 0 [계산] | 0 [계산] | 0 [계산] | 0 [계산] |

`experiment.py`가 Docker replay의 시점마다 쓴 `event` 필드를 집계했다. 중단 시점에 시작만 남은 명령의 반환값은 알 수 없다. 부하 정책의 정식 비교는 [pool 이동 결과](../pool-mover-20261105/README.md)에 있다.

## 원자료와 재계산

표에 든 각 디렉터리의 `events.jsonl`과 `manifest.json`을 함께 보존한다. 있는 경우 `manifest.json`의 `invocation`에 당시 실행 인자도 들어 있다.

~~~bash
cd /Serverless/agent-sandbox-cxl/contention-local
python3 - <<'PY'
from pathlib import Path
from collections import Counter
import json

def counts(path):
    counts = Counter()
    with (path / 'events.jsonl').open() as stream:
        for line in stream:
            if line.strip():
                counts[json.loads(line)['event']] += 1
    return [counts[key] for key in ('session_queued', 'session_start', 'session_end',
                                    'session_failed', 'command_start', 'command_end')]

for path in """
/Serverless/agent-sandbox-cxl/contention-local/real/runs-extreme/k120-ratio-aborted-1793931777
/Serverless/agent-sandbox-cxl/contention-local/real/runs-extreme/k150-shared-failed-1793913917
/Serverless/agent-sandbox-cxl/contention-local/real/runs-pools-grouped/move-0.06s-failed-1793859298
/Serverless/agent-sandbox-cxl/contention-local/real/runs-pools-smoke/move-0.06s
/Serverless/agent-sandbox-cxl/contention-local/real/smoke-cap1
/home/ijkim/agent-sandbox-cxl/harness/trace-replay/results/immediate-cxl-fixture-20261014
""".splitlines():
    if path:
        print(path, *counts(Path(path)))
PY
~~~
