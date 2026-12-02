# PV demote 복사 데몬의 KVM 점검 실행

첫 실행은 DSA 단계에 머물렀고 후속 실행은 전체 점검을 통과했다 [실측]. 후속 실행에서는 CPU와 DSA 요청별 전송량을 남겼다. 성공 응답의 바이트 수는 상태가 정상인 요청만 더한 값이다.

| 실행 | 엔진 | 실행 종료 단계 | 전체 점검 통과 | 요청 수 | 성공 바이트 | fallback 표시 요청 |
|---|---|---|---|---|---|---|
| `kvm-dsa-smoke-20261125` | dsa | dsa [실측] | False [실측] | 로그 없음 | 로그 없음 | 로그 없음 |
| `kvm-dsa-smoke-20261125-2` | cpu | complete [실측] | True [실측] | 1544 [계산] | 3235713024 [계산] | 0 [계산] |
| `kvm-dsa-smoke-20261125-2` | dsa | complete [실측] | True [실측] | 1544 [계산] | 3235614720 [계산] | 0 [계산] |
| `kvm-dsa-smoke-20261125-2` | off | complete [실측] | True [실측] | 로그 없음 | 로그 없음 | 로그 없음 |

`pvcopyd.jsonl`에서 `kind=request`를 골라 `status=0`인 행의 `bytes`를 합했다. 요청별 `fallback` 값이 참이면 한 건으로 셌다. `off`는 데몬을 끈 조건이다. 데몬 로그가 없는 칸에는 합계를 쓰지 않았다. 실행 전체 판정과 종료 단계는 상위 `result.json`의 `passed`와 `stage`다.

## 원자료와 재계산

bud05 `/home/ijkim/agent-sandbox-cxl-wt/39c/experiments/pv-demote/.local`의 두 점검 디렉터리를 보존한다. 설정과 최종 판정은 `result.json`, 실제 복사 요청은 모드별 `pvcopyd.jsonl`에 있다.

~~~bash
cd /home/ijkim/agent-sandbox-cxl-wt/39c/experiments/pv-demote/.local
python3 - <<'PY'
from pathlib import Path
import json

for run in sorted(Path('.').glob('kvm-dsa-smoke-*')):
    status = json.loads((run / 'result.json').read_text())
    for mode in sorted(p for p in run.iterdir() if p.is_dir() and p.name in ('off', 'cpu', 'dsa')):
        raw = mode / 'pvcopyd.jsonl'
        events = None
        if raw.is_file():
            with raw.open() as stream:
                events = [r for line in stream if line.strip()
                          for r in [json.loads(line)] if r.get('kind') == 'request']
        print(run.name, mode.name, status.get('stage'), status.get('passed'),
              len(events) if events is not None else '-',
              sum(r.get('bytes', 0) for r in events if r.get('status') == 0) if events is not None else '-',
              sum(bool(r.get('fallback')) for r in events) if events is not None else '-')
PY
~~~
