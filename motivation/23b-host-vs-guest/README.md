# 2.3 (b) VM 크기별, host가 page를 옮길 때와 guest가 고를 때

**목적.** 대기 중인 VM 하나를 비우는 데 host가 옮길 때와 guest가 고를 때의 CPU core-초와 EPT fault 수를 VM 크기에 따라 비교한다. 슬라이드: `e-hostguest.html`.

## 조건

공유 실행 3(크기 사다리, 2.2 (a))의 두 조건을 쓴다. 같은 microVM, 같은 DRAM 한도, 같은 trace다.

- host가 옮김(2.2 (a)의 방식 3): host가 guest의 쓰임을 모른 채 VM 메모리 뒤의 물리 page를 DRAM에서 CXL로 옮기고 되돌린다.
  - 옮긴 page마다 host의 EPT 항목이 무효가 된다.
  - 다음 접근 때 다시 채운다.
- guest가 고름(2.2 (a)의 방식 4): guest가 마지막 명령이 안 쓴 page를 자기 CXL node로 옮긴다.
  - host는 비워진 DRAM만 거둬 간다.
  - EPT의 CXL 부분은 바뀌지 않는다.

## 설계 상세

| 항목 | 정한 것 |
|---|---|
| VM과 trace | 2.2 (a)의 5대(0.65~4.6 GiB), 같은 15분 |
| DRAM 한도 | 두 조건 모두 VM당 같은 DRAM 상한. 상한은 넉넉히 둬서 비우기 동작만의 비용을 잰다 |
| host CPU | Firecracker 프로세스 CPU, runner thread CPU, daemon `cpu_ns`. DSA 대기는 CPU가 아니므로 따로 적는다 |
| guest CPU | `boundary` 기록의 `guest_system_cpu_ns` |
| EPT fault | KVM VM별 통계 `pf_taken`(debugfs, root runner가 읽음). 비우기 직전, 다음 명령 시작, 끝에 읽어 구간별 차이를 낸다 |
| 바이트 | daemon `copy_bytes`, 방식 3은 복사한 page × 4 KiB |

## 측정

VM 크기별로 잰다.

- CPU core-초: host 쪽(Firecracker 프로세스, runner, daemon, DSA 대기는 제외)과 guest 쪽(`guest_system_cpu_ns`)을 따로 잰다.
- EPT fault 수: KVM이 VM마다 세는 page fault 수다. 비우기 뒤부터 다음 명령 끝까지 센다.
- 옮긴 바이트.
- 다음 명령의 느려짐(2.2 (b)의 정의).

출력: 가로 VM 크기, 세로 VM 하나를 비우는 CPU core-초. EPT fault 수는 표나 보조 그래프로 낸다.

## 실행

공유 실행 3을 쓴다. `CONDS='dram guest host' RUN=1 bash motivation/22a-free-and-return/run-ladder.sh`로 돌린다. host 조건은 구현 뒤에 돈다.

예상 시간: 2.2 (a)에 포함된다(조건 2개 × 약 15분).

## 구현 상태: 일부

있는 것

- guest가 고름: `--boundary idle-budget`.
  - `boundary` 기록에 guest 시간, guest CPU, 반납 page, balloon 시간이 있다.
  - daemon 통계에 복사 바이트와 CPU 시간이 있다.

빠진 것

1. host가 옮김: 2.2 (a)의 방식 3과 같은 구현이다(한 서버 대기 경계 동작).
2. EPT fault 수 수집. KVM의 VM별 통계를 명령 경계마다 읽는다. 후보는 debugfs의 `pf_taken`, `pf_fixed`, 또는 `kvm:kvm_page_fault` tracepoint를 Firecracker pid로 세는 것이다.
3. 분석(작음).

## 막는 문제

- host 조건이 구현되지 않았다.
- pv-demote 시기(11-25~26)의 VM 하나 시험이 같은 방향을 가리켰지만, 그 실측은 틀렸을 수 있어 인용하지 않기로 했다(11-30 결정). 지금 빌드에서 다시 잰다.
