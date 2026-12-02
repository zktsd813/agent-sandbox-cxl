# 메모리 포화 실험의 예비 실행과 수집 중단 구간

10개 [계산] 예비 실행에서 node sampler가 남긴 행 수와 관측 구간을 다시 계산했다. 이 값은 디스크 부족, 파일 수 제한이나 sampler 중단을 겪은 실행에서 실제로 관측한 범위를 보여 준다. 표의 최댓값은 그 범위에서 동시에 살아 있던 VM 수다.

| 실행 | 작업 | node 표본 수 | 최대 live VM | 처음~마지막 표본(초) |
|---|---|---|---|---|
| `20261118T2007-smoke/smoke-known` | rl | 90 [계산] | 2 [계산] | 89.0 [계산] |
| `20261118T2007-smoke/smoke-rl` | rl | 240 [계산] | 4 [계산] | 239.0 [계산] |
| `20261118T2014/1-ci-journal-disks` | ci | 399 [계산] | 505 [계산] | 398.35 [계산] |
| `20261118T2014/1-ci-nofile1024` | ci | 356 [계산] | 401 [계산] | 355.0 [계산] |
| `20261118T2014/1-ci-sampler-died` | ci | 399 [계산] | 512 [계산] | 398.31 [계산] |
| `20261118T2014/1-ci-stopped-node1` | ci | 57 [계산] | 157 [계산] | 56.0 [계산] |
| `20261118T2014/1-rl-hi-nofile1024` | rl | 21 [계산] | 120 [계산] | 20.0 [계산] |
| `20261118T2014/1-swe-hi-diskfull` | swe | 186 [계산] | 96 [계산] | 185.0 [계산] |
| `20261118T2014/1-swe-hi-oom-node1` | swe | 597 [계산] | 160 [계산] | 596.02 [계산] |
| `20261118T2014/2-rl-100-stopped` | rl | 11 [계산] | 16 [계산] | 10.0 [계산] |

실측 입력은 `node.csv`의 `live`와 sampler의 단조 시각 `t_ns`다. 표본이 하나뿐이면 경과 시간을 비워 두었다. 중단된 실행의 전체 수명이나 처리량을 이 구간에서 외삽하지 않았다. 정식 용량·교환 결과는 [포화 실험](../sandbox-footprint-20261118/README.md)에 있다.

## 원자료와 재계산

bud05 `/home/ijkim/agent-sandbox-cxl-latest/experiments/footprint/.local/queue` 아래 표의 실행에 남은 `node.csv`, `run.json`과 VM 로그를 모두 보존한다.

~~~bash
cd /home/ijkim/agent-sandbox-cxl-latest/experiments/footprint/.local/queue
python3 - <<'PY'
from pathlib import Path
import csv, json

def sample(run):
    cfg = json.loads((run / 'run.json').read_text())
    with (run / 'node.csv').open(newline='') as stream:
        samples = list(csv.DictReader(stream))
    live = [int(r['live']) for r in samples if r.get('live')]
    stamps = [int(r['t_ns']) for r in samples if r.get('t_ns')]
    return (cfg.get('workload', '미상'), len(samples), max(live) if live else None,
            round((max(stamps) - min(stamps)) / 1e9, 2) if len(stamps) > 1 else None)

for name in """
20261118T2007-smoke/smoke-known
20261118T2007-smoke/smoke-rl
20261118T2014/1-ci-journal-disks
20261118T2014/1-ci-nofile1024
20261118T2014/1-ci-sampler-died
20261118T2014/1-ci-stopped-node1
20261118T2014/1-rl-hi-nofile1024
20261118T2014/1-swe-hi-diskfull
20261118T2014/1-swe-hi-oom-node1
20261118T2014/2-rl-100-stopped
""".split():
    print(name, *sample(Path(name)))
PY
~~~

## VM 종류별 사전 점검

| 실행 | 작업 | node 표본 수 | 최대 live VM | 관측 구간(초) |
|---|---|---|---|---|
| `ci` | ci | 90 [계산] | 6 [계산] | 89.0 [계산] |
| `rl` | rl | 150 [계산] | 4 [계산] | 149.0 [계산] |
| `swe` | swe | 120 [계산] | 2 [계산] | 119.0 [계산] |

같은 `sample` 함수에 `/home/ijkim/agent-sandbox-cxl-latest/experiments/footprint/.local/smoke-vm` 아래 표의 경로를 넣었다. 각 실행의 `node.csv`와 `run.json`을 그대로 보존한다.
