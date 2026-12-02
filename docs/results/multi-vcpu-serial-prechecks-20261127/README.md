# 다중 vCPU hand-off 예비 실행의 guest 직렬 기록

정식 비교표에 실행 ID가 없는 예비 실행 20회 [계산]에서 해석 가능한 `LAB_JSON` 이벤트 177건 [계산]을 확인했다. 아래 바이트는 양쪽 guest가 공유 메모리 검증에서 보고한 양을 합산한 값이다. 같은 영역의 반복 읽기도 포함한다.

| 실행 ID | 원시 이벤트 | passed | direct_ready | 공유 메모리 검증 바이트 |
|---|---|---|---|---|
| `20261116T020549Z-74zrodjo` | 9 [계산] | 9 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T020615Z-g5zvmu9j` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T020628Z-irf60ju3` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021144Z-67yaecm9` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021329Z-sv1pmh4p` | 9 [계산] | 9 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021341Z-mlj1a331` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021739Z-d8bt0rxo` | 9 [계산] | 9 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021744Z-kzk1_3ep` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021833Z-5n3_ekae` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021840Z-k33oo_l5` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021847Z-0uxdlkg6` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T021855Z-f7fbom1j` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T022057Z-n57ezw8a` | 11 [계산] | 11 [계산] | 0 [계산] | 6758400 [계산] |
| `20261116T022608Z-ujn58fbp` | 11 [계산] | 11 [계산] | 0 [계산] | 6758400 [계산] |
| `20261116T022629Z-yo66r3di` | 10 [계산] | 10 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T023059Z-ulf1pcon` | 11 [계산] | 11 [계산] | 0 [계산] | 6758400 [계산] |
| `20261116T023121Z-lve_fz0v` | 10 [계산] | 10 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T023357Z-6j5oifxw` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T023601Z-krvulpx_` | 9 [계산] | 9 [계산] | 2 [계산] | 6758400 [계산] |
| `20261116T023807Z-d2h1rv2f` | 8 [계산] | 8 [계산] | 2 [계산] | 6758400 [계산] |

`vm-a.serial.log`와 `vm-b.serial.log`를 각각 읽어 guest의 `event`와 `result`를 셌다. `shared_memory`와 `dax_shared_memory`에 기록된 `verified_bytes`만 합쳤다. `direct_ready`는 guest가 준비됐다는 신호다. hand-off 시간의 근거는 [본 실험 결과](../multi-vcpu-handoff-20261116/README.md)에 있다.

## 원자료와 재계산

bud05 `/home/ijkim/agent-sandbox-cxl-latest-mvcpu/implementation/virtual_machine/.local/runs`의 표에 적은 실행을 보존한다. 작은 입력은 각 실행의 두 serial 로그와 설정 `run.json`이다.

~~~bash
cd /home/ijkim/agent-sandbox-cxl-latest-mvcpu/implementation/virtual_machine/.local/runs
python3 - <<'PY'
from pathlib import Path
import json

def serial(run):
    events = []
    for filename in ('vm-a.serial.log', 'vm-b.serial.log'):
        p = run / filename
        if p.is_file():
            for line in p.read_text(errors='replace').splitlines():
                if 'LAB_JSON ' in line:
                    try:
                        events.append(json.loads(line.split('LAB_JSON ', 1)[1]))
                    except ValueError:
                        continue
    shared = [e for e in events if e.get('event') in ('shared_memory', 'dax_shared_memory')]
    return (len(events), sum(e.get('result') == 'passed' for e in events),
            sum(e.get('event') == 'direct_ready' for e in events),
            sum(e.get('verified_bytes', 0) for e in shared))

for name in """
20261116T020549Z-74zrodjo
20261116T020615Z-g5zvmu9j
20261116T020628Z-irf60ju3
20261116T021144Z-67yaecm9
20261116T021329Z-sv1pmh4p
20261116T021341Z-mlj1a331
20261116T021739Z-d8bt0rxo
20261116T021744Z-kzk1_3ep
20261116T021833Z-5n3_ekae
20261116T021840Z-k33oo_l5
20261116T021847Z-0uxdlkg6
20261116T021855Z-f7fbom1j
20261116T022057Z-n57ezw8a
20261116T022608Z-ujn58fbp
20261116T022629Z-yo66r3di
20261116T023059Z-ulf1pcon
20261116T023121Z-lve_fz0v
20261116T023357Z-6j5oifxw
20261116T023601Z-krvulpx_
20261116T023807Z-d2h1rv2f
""".split():
    print(name, *serial(Path(name)))
PY
~~~
