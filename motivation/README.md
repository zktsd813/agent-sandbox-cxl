# Motivation 실험 준비

논문 2장(motivation)의 실험 10개를 준비한 디렉토리다. 실험 조건과 예상 모양은 12-02 실험 계획 덱의 발표자 노트를 따른다. 원본: [slides/experiment-plan-20261202/project/slides/](../slides/experiment-plan-20261202/project/slides/)의 `e-*.html`. 공통 설계(하드웨어, kernel, VM 모양, trace 출처, 반복)는 [DESIGN.md](DESIGN.md)에 있다. 덱의 그래프는 예상 모양일 뿐 실측이 아니다.

## 결론

- 바로 돌릴 수 있는 것은 2.3 (c) 하나다. 고정 DRAM과 공유 예산 비교이고, 약 35분 걸린다.
- 나머지 9개는 구현이 일부 빠졌다.
  - 대부분은 작은 생성기·분석 스크립트다.
  - 큰 구현은 2.2와 2.3 (b)의 비교 방식 세 개다. 압축, host가 VM 전체를 CXL로 옮겼다 되돌리기, lazy restore.
  - 2.3 (a)의 명령별 page 기록 도구가 크다. 예전 도구를 되살려야 한다.
- 첫 hand-off 뒤 드문 guest 메모리 오류는 어느 실험도 막지 않는다. 10개 모두 서버 사이 이동을 쓰지 않는다.
- 실측 합계는 약 17시간(기계 시간)이다. 2.4 (a)의 규칙 3개(약 7.5시간)가 가장 길다.

## 실험별 상태

| 실험 | 구현 상태 | 빠진 것 | 실행 방법 요약 | 예상 시간 | 막는 문제 |
|---|---|---|---|---|---|
| [2.1 (a) 수명 중 상태 비율](21a-wait-share/README.md) | 일부 | `mix_trace.py`의 한 종류만 생성, 상태 비율 분석 | 공유 실행 1: bud05, DRAM only, workload마다 따로, 낮은 부하 | 약 3.5시간(bud04와 나누면 약 2시간) | 없음 |
| [2.1 (b) 대기 길이](21b-wait-lengths/README.md) | 일부 | 대기 분포 분석, snapshot 선(2.2 (a) 뒤) | 공유 실행 1 재사용 | 실행 없음 | 없음 |
| [2.1 (c) 메모리가 먼저 찬다](21c-memory-binds/README.md) | 일부 | VM 수별 분석, vCPU 요청 기준 수용(두 번째 실행) | bud05, DRAM only, 혼합이 수용 한도까지 차게 | 약 70분(+70분) | 없음. CPU가 일찍 찰 위험(이전 실측) |
| [2.2 (a) 비우고 되돌리는 비용](22a-free-and-return/README.md) | 일부 | 압축, host가 VM 전체를 옮기는 대기 동작, 크기 사다리 manifest | 공유 실행 3: bud05, 실제 session 5개(0.5~8 GiB), 방식별 | 약 2시간(하나씩이면 약 5시간) | disk 복원 뒤 드문 무응답(1/3,621) |
| [2.2 (b) 다음 명령 시간](22b-next-command/README.md) | 일부 | lazy restore, host 전체 되돌리기, 가벼운·무거운 명령 분리 | 공유 실행 3 재사용 | 2.2 (a)에 포함 | 2.2 (a)와 같음 |
| [2.3 (a) 명령별 page 재사용](23a-page-reuse/README.md) | 없음 | 명령 경계 page 기록(접근·쓰기), THP 끄기, 분석 | 공유 실행 1에 page 기록을 얹음 | 추가 없음(따로 돌면 약 2~3.5시간) | 구현 없음 |
| [2.3 (b) host vs guest](23b-host-vs-guest/README.md) | 일부 | host가 옮기는 대기 동작, EPT fault 수 수집 | 공유 실행 3의 두 조건 | 2.2 (a)에 포함 | host 조건 구현 없음 |
| [2.3 (c) 고정 vs 공유 예산](23c-dram-follows-running/README.md) | 있음(분석만 빠짐) | 실행 중·대기 중으로 나눈 비율 분석 | bud05, v8h 56대, `trad-576` vs `idle-576`, 600초 | 약 35분 | 예산을 넘는 굶는 VM 허가(넘은 양을 보고) |
| [2.4 (a) 도착 배치와 넘침](24a-placement-unknown/README.md) | 일부 | 배치 규칙 2개, 도착 서버에서 기다리기, 서버 미정 manifest, 구간 분석 | bud05+bud04, DRAM only, fair session 목록, 규칙 3개 | 약 7.5시간(밤) | 없음. 두 서버를 오래 잡음 |
| [2.4 (b) tiering과 DRAM 차이](24b-tiering-gap/README.md) | 일부 | 2.4 (a)와 같은 것 + 원하는 DRAM 매초 계산 | bud05+bud04, 서버마다 CXL 따로, 대기 2초/30초 내리기 | 약 2.5시간 + 시험 30분 | CXL 몫을 나눈 긴 실행 경험 없음, 굶는 VM 허가 |

## 공유 실행

실험 여러 개가 한 실행을 같이 쓴다.

| 공유 실행 | 쓰는 실험 | 스크립트 |
|---|---|---|
| 1. 혼자 재생(DRAM only, 낮은 부하) | 2.1 (a), 2.1 (b), 2.3 (a) | `21a-wait-share/make-traces.sh`, `run-alone.sh` |
| 2. 한도까지 채우기 | 2.1 (c) | `21c-memory-binds/run-fill.sh` |
| 3. 크기 사다리 | 2.2 (a), 2.2 (b), 2.3 (b) | `22a-free-and-return/run-ladder.sh` |
| 4. 고정 vs 공유 예산 | 2.3 (c) | `23c-dram-follows-running/run.sh` |
| 5. 두 서버 도착 배치 | 2.4 (a), 2.4 (b)의 DRAM only | `24a-placement-unknown/run.sh` |
| 6. 두 서버 tiering | 2.4 (b) | `24b-tiering-gap/run.sh` |

모든 스크립트는 기본으로 계획 검사(`--describe`)만 한다. 이때 root, 잠금, 장치를 건드리지 않는다. `RUN=1`일 때만 실측한다. 구현이 빠진 조건은 돌지 않고 `구현 필요: ...`를 출력한다. 공통 설정은 [env.sh](env.sh)에 있다. bundle은 12-02 정리 뒤의 `~/agent-sandbox-cxl-builds/merge67`이다(bud04에도 같은 경로).

## 구현 묶음

빠진 것을 파일이 겹치지 않게 묶었다. 묶음끼리는 병렬로 맡길 수 있다. 단 D는 C와 `harness/experiment.py`가 겹친다.

| 묶음 | 내용 | 파일 | 크기 |
|---|---|---|---|
| A. trace·분석 | `mix_trace.py --only`, 분석 스크립트. 분석 대상은 2.1 (a)(b)(c)의 상태 비율·대기 분포·VM 수별 비율, 2.3 (c)의 두 비율, 2.4의 서버별 수요·구간, `wslow.py`의 가벼운·무거운 명령 분리 | `traces/mix_trace.py`, `analysis/` 새 파일 | 작음 |
| B. 두 서버 배치 | 배치 규칙(VM 수, 무작위), 도착 서버에서 기다리기, `pair_trace.py`(브랜치 `trace-pair`를 합친 뒤)의 서버 미정 manifest, 2.1 (c)의 vCPU 기준 수용 | `harness/fc_steady.py`, `traces/pair_trace.py` | 작음 |
| C. 비교 방식 | 압축(제안: tmpfs snapshot + zstd), host가 VM 전체를 옮기는 대기 동작, lazy restore, EPT fault 수, 크기 사다리 manifest | `runner/e2_host.py`, `harness/experiment.py`, Firecracker patch 가능성 | 큼 |
| D. page 기록 | 예전 `memscan.py`를 되살려 명령 경계에 맞춤, dirty log, guest RAM THP 끄기 | 새 도구 + `harness/experiment.py` 경계 hook | 중간 |

## 제안하는 실행 순서

0. 새 host kernel을 `kernel/host/`에서 빌드하고, 승인 뒤 두 서버에 설치한다. 실험 전체를 한 kernel에서 돈다([DESIGN.md](DESIGN.md) 2장, 6장). swap 끄기와 KSM 맞추기도 이때 한다.
1. 2.3 (c)를 돈다(bud05, 약 35분). 구현이 필요 없다. 새 kernel 전에 돌리면 미리보기로만 쓴다.
2. 묶음 A와 B를 Codex 두 개에 맡긴다. 끝나면 공유 실행 1과 2를 돈다.
   - 공유 실행 1은 bud05와 bud04에 나눠 약 2시간이다.
   - 공유 실행 2(2.1 (c))는 약 70분이다.
   - 2.3 (a)의 page 기록이 아직 없으면 공유 실행 1은 그것 없이 먼저 돈다.
3. 2.4 (a)를 밤에 돈다(두 서버, 규칙 3개, 약 7.5시간).
4. 묶음 C를 맡기고 공유 실행 3을 돈다(약 2시간). 압축 방법은 그 전에 정해야 한다.
5. 묶음 D가 되면 2.3 (a)를 따로 돈다. 2.4 (a)의 가장 좋은 규칙이 나오면 2.4 (b)를 돈다(30분 시험 뒤 약 2.5시간).

분석만으로 미리 볼 수 있는 것도 있다(실행 없음, 분석 승인 필요).

- 2.1 (a)(b)(c): `reference-runs/wi-20261201`(12-01, DRAM only, 혼합, 한도까지)
- 2.3 (a): 11-28 step-locality 원자료(1초 접근 bit, 6종류 96대)

조건이 슬라이드와 다르므로 모양 확인용으로만 쓴다.

## 지킬 규칙

- 실험, 분석 실행, Codex 실행은 사용자 승인 뒤에 한다.
- bud04/bud05의 NUMA 0만 쓴다. 측정 중에는 lab.lock과 quiet.lock을 잡는다(`scripts/root-lab.sh`). `dcdctl add/release`는 먼저 묻는다.
- 실제 image의 실제 명령만 쓴다. 합성 부하는 쓰지 않고, 시뮬레이션으로 실측을 대신하지 않는다.
- 실험 코드에 audit, hash, checksum 검사를 넣지 않는다.
- tail latency 지표는 쓰지 않는다.
- 배치는 현재 상태만 본다. 예측은 쓰지 않는다.
- push는 승인 뒤에 한다.
