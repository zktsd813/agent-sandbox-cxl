# Firecracker 경합 실험의 예비 실행과 구간별 명령 재생

동시 재생과 단독 기준 실행 26회 [계산]에서 명령 기록 553346개 [계산]를 다시 셌다. 완료 시각이 없는 실행은 남은 기록까지만 포함했다.

| 원시 실행 | 방식 | sandbox 기록 또는 단독 CSV 수 | 명령 기록 수 | 반환값 비교 가능 | 불일치 |
|---|---|---|---|---|---|
| `runs/20261026T122419Z-solo-yx004zev` | solo | 1 [계산] | 40 [계산] | 39 [계산] | 0 [계산] |
| `runs/20261026T123907Z-solo-52slpifl` | solo | 3 [계산] | 264 [계산] | 261 [계산] | 1 [계산] |
| `runs/20261026T124158Z-pilot-k8-none-g8-v1-ssmoke-bqo6mtkk` | pilot | 16 [계산] | 585 [계산] | 584 [계산] | 0 [계산] |
| `runs/20261026T124617Z-pilot-k16-none-g8-mhand-off-v1-ssmoke-move-r25zuw4z` | pilot | 32 [계산] | 958 [계산] | 957 [계산] | 0 [계산] |
| `runs/20261029T045319Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-4_e2pbx6` | pilot | 96 [계산] | 10236 [계산] | 10158 [계산] | 233 [계산] |
| `runs/20261029T052504Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-45dpi8xw` | pilot | 96 [계산] | 10236 [계산] | 10158 [계산] | 265 [계산] |
| `runs/20261029T072444Z-solo-_cpgeqzo` | solo | 384 [계산] | 38061 [계산] | 37691 [계산] | 531 [계산] |
| `runs/20261030T060036Z-solo-b84olegp` | solo | 384 [계산] | 40078 [계산] | 39737 [계산] | 497 [계산] |
| `runs/20261030T061203Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-lprg1qib` | pilot | 384 [계산] | 40078 [계산] | 39737 [계산] | 299 [계산] |
| `runs/20261030T065647Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-lh1w3d07` | pilot | 384 [계산] | 40078 [계산] | 39737 [계산] | 237 [계산] |
| `runs/20261030T074214Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-n8lyllvi` | pilot | 384 [계산] | 40078 [계산] | 39737 [계산] | 294 [계산] |
| `runs/20261030T082806Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-uwj7wunj` | pilot | 384 [계산] | 40078 [계산] | 39737 [계산] | 294 [계산] |
| `runs/20261030T091340Z-pilot-k96-all-g8-plan0-1-v1-splan-seg0-ycehpilw` | pilot | 384 [계산] | 40078 [계산] | 39737 [계산] | 211 [계산] |
| `runs/20261030T112821Z-solo-7uja8grg` | solo | 384 [계산] | 36934 [계산] | 36567 [계산] | 464 [계산] |
| `runs/20261030T113811Z-pilot-k96-none-g8-plan2-3-v1-splan-seg1-y2d4zdpz` | pilot | 384 [계산] | 36934 [계산] | 36567 [계산] | 466 [계산] |
| `runs/20261030T121926Z-pilot-k96-none-g8-plan2-3-v1-splan-seg1-s1kn3zd8` | pilot | 384 [계산] | 36934 [계산] | 36567 [계산] | 475 [계산] |
| `runs/20261030T130102Z-pilot-k96-none-g8-plan2-3-mhand-off-v1-splan-seg1-xvycvyln` | pilot | 384 [계산] | 36934 [계산] | 36567 [계산] | 425 [계산] |
| `runs/20261030T134217Z-pilot-k96-none-g8-plan2-3-mhand-off-v1-splan-seg1-l66hxklg` | pilot | 384 [계산] | 36934 [계산] | 36567 [계산] | 441 [계산] |
| `runs/20261030T142350Z-pilot-k96-all-g8-plan2-3-v1-splan-seg1-5z_9d_x0` | pilot | 192 [계산] | 18524 [계산] | 18339 [계산] | 445 [계산] |
| `runs/20261102T040128Z-pilot-k16-none-g8-v1-ssmt-smoke-ww078rkp` | pilot | 32 [계산] | 1067 [계산] | 1064 [계산] | 7 [계산] |
| `runs/20261102T044623Z-pilot-k8-none-g8-v1-shost-smoke-xcy8qet5` | pilot | 16 [계산] | 194 [계산] | 189 [계산] | 3 [계산] |
| `runs/20261102T055110Z-pilot-k8-none-g8-v1-sdens-smoke-wrn2_7d2` | pilot | 16 [계산] | 62 [계산] | 61 [계산] | 0 [계산] |
| `runs/20261106T061351Z-pilot-k24-none-v1-ssys-k24-bj2phin0` | pilot | 112 [계산] | 7273 [계산] | 7207 [계산] | 96 [계산] |
| `runs/20261106T062503Z-pilot-k96-none-v1-ssys-k96-q3hid8oi` | pilot | 408 [계산] | 27864 [계산] | 27629 [계산] | 165 [계산] |
| `runs/20261106T063613Z-pilot-k96-none-v1-ssys-node-a-73vzai1e-aborted` | pilot | 121 [계산] | 9045 [계산] | 8941 [계산] | 37 [계산] |
| `runs-smoke-sync` | pilot | 32 [계산] | 3799 [계산] | 3772 [계산] | 13 [계산] |

`pilot`은 `sandbox.py`가 여러 Firecracker microVM에 trace를 재생한 기록이다. `solo`는 trace별 단독 실행이다. 조건은 각 `run.json`의 vCPU, 배치, 이동 방식, LLM 대기 배율, seed에 있다. `pilot`은 `sandboxes.jsonl`의 실제 명령 행에서 `rc`와 `expected`를 비교했다. `solo`는 trace별 `commands.csv`의 `matches`가 명시된 행을 썼다. 자료 없음은 원시 명령표가 없다는 뜻이다. 행 수에는 반복된 명령도 포함한다. 경과 시간이나 이동 효과의 비교에는 대응 조건과 seed가 필요하다.

## 원자료와 재계산

bud05 `/Serverless/agent-sandbox-cxl/contention-local` 아래 표에 적은 디렉터리를 통째로 보존한다. 요약에 쓰인 입력은 `run.json`, trace별 `commands.csv`와 실행별 `sandboxes.jsonl`이다. 다음 명령으로 저장된 표를 다시 낸다.

~~~bash
cd /Serverless/agent-sandbox-cxl/contention-local
python3 - <<'PY'
from pathlib import Path
import json, csv

def counts(run):
    if (run / 'sandboxes.jsonl').is_file():
        with (run / 'sandboxes.jsonl').open() as stream:
            rows = [json.loads(line) for line in stream if line.strip()]
        commands = [c for row in rows for c in row.get('commands', [])]
        comparable = [c for c in commands if c.get('expected') is not None and c.get('rc') is not None]
        return ('pilot', len(rows), len(commands), len(comparable),
                sum(c['rc'] != c['expected'] for c in comparable))
    files = sorted(run.glob('*/commands.csv'))
    if files:
        rows = []
        for f in files:
            with f.open(newline='') as stream:
                rows.extend(csv.DictReader(stream))
        compared = [r for r in rows if str(r.get('matches', '')).lower() in ('true', 'false')]
        return ('solo', len(files), len(rows), len(compared),
                sum(r['matches'].lower() == 'false' for r in compared))
    return ('기록 없음', None, None, None, None)

for name in '''
runs/20261026T122419Z-solo-yx004zev
runs/20261026T123907Z-solo-52slpifl
runs/20261026T124158Z-pilot-k8-none-g8-v1-ssmoke-bqo6mtkk
runs/20261026T124617Z-pilot-k16-none-g8-mhand-off-v1-ssmoke-move-r25zuw4z
runs/20261029T045319Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-4_e2pbx6
runs/20261029T052504Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-45dpi8xw
runs/20261029T072444Z-solo-_cpgeqzo
runs/20261030T060036Z-solo-b84olegp
runs/20261030T061203Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-lprg1qib
runs/20261030T065647Z-pilot-k96-none-g8-plan0-1-v1-splan-seg0-lh1w3d07
runs/20261030T074214Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-n8lyllvi
runs/20261030T082806Z-pilot-k96-none-g8-plan0-1-mhand-off-v1-splan-seg0-uwj7wunj
runs/20261030T091340Z-pilot-k96-all-g8-plan0-1-v1-splan-seg0-ycehpilw
runs/20261030T112821Z-solo-7uja8grg
runs/20261030T113811Z-pilot-k96-none-g8-plan2-3-v1-splan-seg1-y2d4zdpz
runs/20261030T121926Z-pilot-k96-none-g8-plan2-3-v1-splan-seg1-s1kn3zd8
runs/20261030T130102Z-pilot-k96-none-g8-plan2-3-mhand-off-v1-splan-seg1-xvycvyln
runs/20261030T134217Z-pilot-k96-none-g8-plan2-3-mhand-off-v1-splan-seg1-l66hxklg
runs/20261030T142350Z-pilot-k96-all-g8-plan2-3-v1-splan-seg1-5z_9d_x0
runs/20261102T040128Z-pilot-k16-none-g8-v1-ssmt-smoke-ww078rkp
runs/20261102T044623Z-pilot-k8-none-g8-v1-shost-smoke-xcy8qet5
runs/20261102T055110Z-pilot-k8-none-g8-v1-sdens-smoke-wrn2_7d2
runs/20261106T061351Z-pilot-k24-none-v1-ssys-k24-bj2phin0
runs/20261106T062503Z-pilot-k96-none-v1-ssys-k96-q3hid8oi
runs/20261106T063613Z-pilot-k96-none-v1-ssys-node-a-73vzai1e-aborted
runs-smoke-sync
'''.split():
    print(name, *counts(Path(name)))
PY
~~~
