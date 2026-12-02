# 이번 turn만 DRAM: 데스크톱 VM 파일럿 (2026-11-23)

질문(사용자, 11-23): 이전 turn까지의 데이터를 모두 CXL에 두고, 지금 turn의 명령이 새로 잡는 메모리(heap 등)만 DRAM에 두면 slowdown이 얼마인가.

11-13 container 측정([motivation-scenarios 3.12절](../motivation-scenarios-20261113/README.md))에서는 이전 상태를 CXL에 둔 채 무거운 명령만 DRAM에서 돌린 tax가 +2%였다. 다만 그때 남긴 한계가 둘이었다. VM 안에서는 구현하지도 재지도 않았고, 이전 상태를 계속 다시 쓰는 오래 사는 process도 재지 않았다. 이 파일럿은 둘 다 있는 OSWorld 데스크톱 VM(QEMU/KVM, 4 GiB, vCPU 4)에서 쟀다.

## 결론

1. **VM에서도 측정할 수 있다.** host에서 VM 메모리 전체를 turn 경계마다 CXL로 옮기고, 새 host page는 DRAM에 잡히게 했다. 확인한 것:
   - 끝났을 때 split VM의 page는 CXL에 3.2~3.6 GiB, DRAM에 8~58 MiB였다.
   - 옮기는 시간은 동작당 중앙값 0.03~0.12초, 최대 1.2초였다. 모두 LLM 대기 안에서 끝나 다음 동작이 늦어진 적이 없다.
   - 처음 한 번 전체를 옮길 때는 2.4 GiB에 1.7초(약 1.4 GiB/s)였다.
2. **데스크톱 VM에서는 새 메모리만 DRAM에 두어도 tax가 거의 줄지 않았다.** VM CPU 시간 기준이다.
   - Chrome task: 전부 CXL +30%, split +34%.
   - GIMP task: 전부 CXL +64%, split +75%.
   - 동작마다 새로 잡힌 메모리는 중앙값 38~104 MiB다. CXL에 남은 3.3 GiB에 비해 작다.
   - 일은 앞 turn에 메모리를 잡은 오래 사는 process(X server, compositor, Chrome, GIMP, guest 안 server)가 한다. 그 메모리가 모두 CXL에 있다.
3. **동작마다 새로 뜨는 process 부분만 일부 되찾았다.**
   - 동작 실행 시간(OSWorld는 동작마다 새 python process로 pyautogui를 돈다): 전부 CXL +16%·+32%가 split에서 +9%·+23%로 줄었다.
   - 화면 캡처(오래 사는 server와 X): +32%·+31%가 split에서 +31%·+26%로 거의 그대로다.
   - 명령마다 새 process를 띄우는 SWE container의 +2%와 갈리는 지점이다.
4. **판단.** 오래 사는 process가 있는 VM급 workload에서 "새 할당만 DRAM"은 부족하다. 지금 turn이 건드리는 page가 대부분 앞 turn에 잡힌 것이기 때문이다.
   - 11-22 측정에서 데스크톱 VM page의 74%가 30초 안에 다시 쓰였다. 식은 page는 26%뿐이다.
   - DRAM에 둘 것을 정하려면 할당 시점이 아니라 최근 접근으로 골라야 한다. 예를 들어 앞 turn에 쓴 page를 올리고 식은 page만 내리는 방식이다. 그래도 데스크톱 VM에서 CXL로 갈 수 있는 몫은 식은 26% 안팎이다(추정).

## 방법

| 항목 | 값 |
|---|---|
| VM | OSWorld Ubuntu qcow2(guest kernel 6.5.0-15), QEMU 8.2/KVM, 4 GiB, vCPU 4, VGA 1920x1080. 한 번에 VM 하나. CPU 4-31·68-95, 측정 process는 0-3·64-67 |
| 재생 | 11-22 `desktop_vm.py`의 open-loop 재생. setup 뒤 기록된 시각에 동작을 보내고, 동작마다 screenshot을 찍는다 |
| task | Chrome `9f935cce`(Claude 3.7 15-step 기록, 동작 8개), GIMP `e2dd0213`(Claude 3.7 100-step 기록, 동작 19개) |
| 조건 | **DRAM**: QEMU 메모리를 node 0에 묶는다. **CXL**: node 2(DCD, 지연 661 ns, 읽기 10.3 GB/s)에 묶는다. **split**: {0,2}에 묶고, 준비가 끝난 때와 매 동작(+ screenshot) 뒤에 `migratepages PID 0 2`로 VM 전체를 node 2로 옮긴다 |
| 새 메모리를 DRAM으로 | guest free page reporting(virtio-balloon)의 order를 9에서 0으로 낮췄다(guest 안 `/sys/module/page_reporting/parameters/page_reporting_order`). guest가 해제한 page는 host로 돌아가고, 다시 쓰일 때 새 host page로 잡혀 node 0에 간다. 세 조건 모두 같게 했다 |
| NUMA balancing | host에서 켜져 있다(`kernel.numa_balancing=1`, 바꾸지 않았다). node 0에만 묶으면 옮긴 page를 다시 node 0으로 당겨 온다. 그래서 split은 {0,2}로 묶었다. 묶음 안에 있는 page는 옮기지 않는다 |
| 반복 | (task, 조건)마다 2번, 12번의 순서를 섞었다(seed 1). 측정 잠금(`.codex-runs/lab.lock`, `quiet.lock`)을 독점했다 |
| 지표 | 동작 i의 시작부터 동작 i+1의 시작까지 QEMU process와 vCPU thread의 CPU 시간(schedstat, 100 ms). 동작 실행 ms, screenshot ms. 동작마다 반복의 중앙값을 내고 동작들을 더했다 |

## 결과

| task | 조건 | VM CPU(초) | DRAM 대비 | 동작 실행 합(초) | DRAM 대비 | screenshot 합(초) | DRAM 대비 | 반복별 CPU 합 |
|---|---|---|---|---|---|---|---|---|
| Chrome | DRAM | 35.3 | | 1.26 | | 0.72 | | 37.4, 33.1 |
| Chrome | CXL | 45.9 | +30% | 1.66 | +32% | 0.95 | +31% | 50.1, 41.7 |
| Chrome | split | 47.0 | +34% | 1.55 | +23% | 0.91 | +26% | 38.9, 55.2 |
| GIMP | DRAM | 24.2 | | 5.19 | | 1.24 | | 25.6, 22.8 |
| GIMP | CXL | 39.7 | +64% | 6.03 | +16% | 1.65 | +32% | 36.4, 43.1 |
| GIMP | split | 42.3 | +75% | 5.64 | +9% | 1.62 | +31% | 40.9, 43.7 |

| task | split: 동작마다 새로 DRAM에 잡힌 메모리 | 옮긴 시간 |
|---|---|---|
| Chrome | 중앙값 104 MiB, 최대 1.58 GiB(탭을 여는 동작) | 중앙값 0.12초, 최대 1.19초 |
| GIMP | 중앙값 38 MiB, 최대 467 MiB | 중앙값 0.03초, 최대 0.41초 |
| LibreOffice Calc(메커니즘 점검 1번) | click마다 25~40 MiB | 0.02~0.03초 |

- 동작별 CPU는 흔들림이 크다. 같은 동작이 DRAM보다 CXL에서 적게 나오는 경우도 있다. 앱이 뒤에서 하는 일이 다음 동작 구간으로 넘어가기 때문이다. 그래서 동작들을 더한 값만 비교했다.
- 반복 사이 흔들림이 10~30%다. 특히 Chrome split의 두 번이 38.9와 55.2로 갈렸다. GIMP는 두 번 모두 split ≥ CXL이었다.
- split이 CXL보다 조금 큰 것은 옮기는 비용일 수 있다. 옮기는 동안 page mapping이 풀리고, 다시 잡을 때 fault가 난다. 이 비용을 따로 떼어 재지는 않았다.

원자료: `/Serverless/agent-sandbox-cxl/osworld/runs/20261123-turn-split/`(git 밖). 동작별 표는 [summary/steps.csv](summary/steps.csv), 요약은 [summary/report.txt](summary/report.txt), 메커니즘 점검 출력은 [summary/pilot.log](summary/pilot.log)에 있다.

## 한계

- task 2개, 조건마다 2번이다. 방향을 보는 파일럿이다.
- CPU 시간에는 동작과 무관한 guest 배경 일(GNOME, 앱의 뒤 작업)도 들어 있다.
- DCD가 느린 장치다. 더 빠른 CXL에서는 CXL 조건의 tax 자체가 작아진다.
- guest page cache도 옮겼다. 이전 turn이 읽은 파일은 CXL에서 읽힌다(의도한 조건).
- 재생은 기록된 Claude 3.7 속도다(생각 시간 중앙값 11~13초). 최신 agent는 3~6초다(CUA Speedrun 기록).
- split은 VM 전체를 옮기는 방식이다. 우리 설계(guest RAM과 EPT를 CXL에 둠)에서 hypervisor가 새 guest page만 DRAM으로 매핑하는 경우와 같은 배치다. 다만 그 구현으로 잰 것은 아니다.

## 다음

- 최근 접근 기준 배치: turn 경계에서 일정 시간 넘게 안 쓴 page만 CXL로 내리고, 나머지는 DRAM에 둔다. 식은 기준(10·30·120초)별로 tax와 DRAM 몫을 낸다.
- 명령마다 새 process를 띄우는 VM workload(Terminal-Bench의 QEMU task, Cybench)에서 split을 다시 잰다.
- 반복을 늘리고 task를 넓힌다. 옮기는 비용만 따로 보는 대조 조건도 더한다.

## 다시 돌리는 방법

```bash
cd experiments/desktop-vm
python3 turn_split.py OUT 2 "gimp/e2dd0213-26db-4349-abe5-d5667bfd725c@claude-3-7-sonnet-20250219-100steps" \
  "chrome/9f935cce-0a9f-435f-8007-817732bfc0a5@claude-3-7-sonnet-20250219-15steps"
python3 -I turn_split_report.py OUT summary/steps.csv
```
