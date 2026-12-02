# Agent sandbox의 메모리 계층과 서버 간 불균형

## 0. 결론 먼저

- **대기 길이에 따라 DRAM → CXL → 디스크를 쓴다.** 짧은 대기에는 지난 명령에서 쓰지 않은 페이지만 CXL로 옮겨 DRAM을 돌려준다. 긴 대기에는 VM을 디스크에 저장해 CXL도 비운다. 같은 DRAM 상한에서 가중 느려짐은 디스크 계층을 켠 방식이 [계산] 1.100~1.115배, 가장 강한 비교 대상인 keep-alive snapshot이 [계산] 2.515~2.631배였다(각 두 실행). [계층과 keep-alive 실측](results/tiers-overnight-20261202/)
- **서버 사이의 메모리는 공유 CXL pool로, CPU는 cross-node context switch로 다룬다.** VM은 다음 명령을 다른 서버에서 실행할 수 있다. 그 서버는 CXL에 남은 메모리와 실행 중 쓰던 주소 변환 표를 이어 쓴다. 실장비에서 CPU 불균형과 강제 이동 비용을 각각 확인했다. 어떤 VM을 언제 옮길지는 아직 정하지 않음. [CPU 불균형 실측](results/wide-burst-vcpu8-20261130/) [강제 이동 실측](results/overnight-20261130/)

[실측]은 장비에서 얻은 값, [계산]은 실측값으로 계산한 값, [가정]은 실험이나 설계에서 정한 값, [문헌]은 논문이나 운영자 자료의 값이다. 장비에서 얻은 값에는 실행 횟수를 적는다.

## 1. 전제와 출처

[문헌] DeepSeek DSec은 높은 밀도로 배치할 때 sandbox가 계속 잡고 있는 메모리가 클러스터 용량을 제한한다고 보고했다. Railway는 초기 Metal 사이트에서 대개 CPU보다 메모리가 먼저 부족했다고 밝혔다. Meta Vistara는 범용 서버 가운데 [문헌] 43.7%가 메모리 용량에 제약받았다고 보고했다. Amazon Sandman과 VenusRL에서 먼저 찬 것은 **예약한 메모리**다. [DSec](https://arxiv.org/html/2609.22978) [Railway Metal](https://blog.railway.com/p/railway-metal-gen-2) [Meta Vistara](https://aisystemcodesign.github.io/papers/isca26/vistara_camera_ready.pdf) [Sandman](https://arxiv.org/abs/2610.39711) [VenusRL](https://arxiv.org/abs/2610.03286)

메모리 여유를 보고 VM을 배치해도 한 서버에 필요한 메모리가 다른 서버에 남을 수 있다. 서버마다 명령이 겹치는 시점도 다르다. [문헌] Pond(ASPLOS ’23)는 운영 클러스터에서 서버에 남아 다른 서버가 쓸 수 없는 메모리를 관측했다. Lu 등(2017)은 Alibaba 기록에서 자원 사용의 공간·시간 불균형을 분석했다. Sandpiper(NSDI ’07)는 서버 과부하를 감지해 VM을 옮기는 고전적 해법이다. [Pond](https://www.microsoft.com/en-us/research/publication/pond-cxl-based-memory-pooling-systems-for-cloud-platforms/) [Lu 등](https://doi.org/10.1109/BIGDATA.2017.8258257) [Sandpiper](https://www.usenix.org/conference/nsdi-07/black-box-and-gray-box-strategies-virtual-machine-migration)

## 2. 기여 1 — 대기 길이 사다리

한 step은 sandbox가 도구 명령 하나를 실행하는 구간이다. 대기는 그 명령이 끝난 뒤 다음 명령 요청이 오기 전까지다. 이 동안 VM은 메모리를 계속 갖고 있지만 다음 명령이 언제 올지는 모른다.

E2B와 Google Agent Substrate는 sandbox를 멈췄다가 snapshot으로 복원하는 기능을 제공한다. snapshot과 압축은 메모리를 절약하고 다음 접근에 복원 비용을 낸다는 점에서 같은 계열이다. 사용자 응답을 기다리는 긴 대기에서는 이 비용을 드물게 낸다. RL 학습이나 짧은 LLM 대기처럼 명령 사이가 가까우면 저장·복원이나 압축·해제를 자주 하게 된다. 가장 강한 snapshot 비교 대상은 **keep-alive**다. 정한 시간만큼 DRAM에 두다가 snapshot을 만들고, 예산이 부족하면 가장 오래 쉰 VM부터 저장한다. [E2B sandbox 수명 주기](https://github.com/e2b-dev/E2B/blob/main/packages/js-sdk/src/sandbox/index.ts) [Google Agent Substrate](https://docs.cloud.google.com/kubernetes-engine/ai-ml/about-agent-substrate) [AgentZip](https://arxiv.org/abs/2609.11294)

- **DRAM.** 실행 중인 VM들이 서버의 DRAM 예산을 함께 쓴다. 게스트가 더 요청하면 데몬이 남은 예산을 확인한다. 예산이 부족하면 새 페이지는 CXL에서 할당할 수 있다.
- **CXL.** DRAM에서 CXL로 페이지를 옮기는 것을 demotion, CXL에서 DRAM으로 옮기는 것을 promotion이라 한다. 현재 구현은 [가정] 대기가 2초 이어지면 지난 명령에서 쓰지 않은 DRAM 페이지를, 30초 이어지면 이동 가능한 나머지 페이지를 demotion한다. 빈 DRAM은 서버에 반납한다. 먼저 다음 명령이 오면 예약된 처리를 건너뛴다. 게스트는 CXL의 페이지를 그 자리에서 읽고, Linux tiering은 접근에 따라 promotion할 수 있다.
- **디스크.** 더 오래 쉰 VM은 상태와 메모리를 디스크에 저장한다. DRAM, CXL 페이지와 VM의 pool 등록을 반납한다. 다음 명령 전에 복원한다. DRAM 우선으로 설정하면 예산에 들어가는 부분은 DRAM에, 나머지는 CXL에 놓는다. 디스크 대기 문턱은 실행에서 정한다. 현재 측정에서 낮은 비용을 보인 후보는 [가정] 60초와 DRAM 우선 복원이다. [디스크 계층 실측](results/tiers-overnight-20261202/)

목표는 짧은 대기가 섞인 환경에서도 snapshot에 가까운 밀도를 얻으면서 느려짐을 줄이는 것이다. 밀도는 같은 느려짐 한도 안에서 동시에 유지할 수 있는 VM 수로 비교한다. 느려짐 한도는 아직 정하지 않음. 밀도 차이도 아직 재지 않았다.

## 3. 기여 2 — 서버 간 불균형

- **메모리 불균형.** 각 서버의 DRAM은 그 서버가 맡고, 어느 서버에서든 늘어난 VM 메모리는 공용 CXL pool에 둘 수 있다. 서버별로 따로 둔 CXL 용량과 공유 pool의 차이는 같은 총 메모리에서 비교한다.
- **CPU 불균형.** VM이 쉬는 동안 다음 명령을 실행할 서버를 바꾸는 것이 cross-node context switch다. 코드와 파일 이름의 `hand-off`와 `handoff`가 같은 뜻이다. 출발 서버는 로컬 DRAM에 남은 페이지를 공유 CXL에 준비하고 가상 CPU(vCPU)와 장치 상태를 전달한다. VM 메모리와 EPT(Extended Page Tables, 게스트 물리 주소를 서버 물리 주소로 바꾸는 표)는 CXL에 남는다. 도착 서버는 같은 VM의 EPT를 재사용해 실행을 잇는다.
- **검증용 trace.** 실제 이미지에서 기록된 명령을 재생한다. 의도적으로 VM 수를 다르게 두는 경우, VM 수를 맞추고 CPU가 집중되는 시점이나 강도를 다르게 하는 경우, 시작 시 예상 메모리를 맞추고 CPU 부하를 다르게 하는 경우를 비교한다. 같은 메모리 조건에서는 실제 점유량도 확인한다. 재료는 SWE-bench Multilingual 명령, 같은 이미지의 RL rollout, Terminal-Bench 명령이다. 계층 정책은 대기 길이와 지난 명령에서 쓰지 않은 메모리를 본다. 이동 정책의 입력 후보는 짧은 시간에 집중되는 CPU 수요다. `RL`이나 `coding`은 재료 이름이다. [Trace 생성기](../traces/)

## 4. 설계와 구현 상태

### 만든 것

- **Pool VM.** 연구 방식의 모든 VM이 pool을 쓴다. [가정] 게스트 node 0은 호스트의 DRAM과 vCPU를 갖고, 게스트 node 1은 CPU가 없는 CXL 노드다. Firecracker가 게스트에 HMAT(Heterogeneous Memory Attribute Table, 메모리 지연과 대역폭을 알리는 ACPI 표)를 제공하므로 Linux가 CXL을 느린 계층으로 인식한다. 초기 VM과 교체 VM은 template snapshot에서 시작한다. [Firecracker 패치](../patches/firecracker/) [게스트 커널 패치](../patches/linux-guest/)
- **공유 CXL.** DCD(Dynamic Capacity Device, 호스트에 내줄 CXL 메모리 용량을 나눌 수 있는 장치)를 이 구성에서는 고정 용량으로 매핑한다. [가정] 레인 하나는 메타데이터 구역이고, 데이터 레인은 31개이며 각각 2 GiB다. VM 메모리와 EPT, VM별 메타데이터는 pool 레인에 둔다. VM별 메타데이터에는 소유권, 쓰기 기록, 상태 교환용 메일박스가 들어간다. [호스트 커널 패치](../patches/linux-host/) [e2pool 모듈](../host/e2pool/)
- **DRAM 예산과 수용.** `pvcopyd-fleet`는 DSA(Data Streaming Accelerator, 페이지 복사를 맡는 Intel 가속기), 페이지 반납, DRAM 예산을 처리한다. 호스트 DRAM에서 VM 외 사용량과 실행기 여유분을 빼 예산을 계산하거나 값을 직접 준다. VM 수용은 사전 메모리 추정치와 DRAM·CXL·디스크 여유로 결정한다. CXL이 부족하면 오래 쉰 VM부터 디스크에 저장하고, 신규 시작과 복원은 자리를 기다린다. 데몬과 반납 스레드의 CPU 우선순위는 실행에서 지정할 수 있다. 디스크 저장과 다음 명령 시작이 겹치면 이미 깨어난 VM의 저장을 취소한다. [호스트 데몬](../host/daemon/) [계층·예산·수용 실측](results/tiers-overnight-20261202/)
- **강제 이동.** 두 실서버가 같은 물리 주소에 pool을 매핑한다. 서버 간 캐시가 자동으로 일치하지 않으므로, 출발 서버는 게스트와 장치의 쓰기 기록을 바탕으로 변경 데이터를 CXL에 반영한다. 도착 서버는 자기 캐시의 해당 내용을 무효화하고 EPT를 재사용한다. VMCS(Virtual Machine Control Structure, CPU가 사용하는 가상화 제어·실행 상태 구조체)는 서버마다 따로 만들고 vCPU 상태를 복원한다. 현재 검증은 재생기가 명령 경계의 이동을 지정하거나 테스트에서 출발·도착 서버를 강제로 번갈아 선택하는 방식이다. [실행기](../runner/) [두 서버 재생기](../harness/experiment.py) [강제 이동 실측](results/overnight-20261130/)

### 시뮬레이션만

서버별 CXL 확장과 공유 pool을 같은 총 용량으로 비교한 결과는 시뮬레이션 단계다. 두 서버에서 같은 조건으로 다시 잰 값이 필요하다.

### 아직 정하지 않음

- 어느 VM을 언제 옮길지, 도착 서버에 CPU와 DRAM이 얼마나 남아야 할지 아직 정하지 않음. 실측은 trace에 정한 배치와 재생기의 강제 이동을 사용한다.
- 디스크 대기 문턱, 게스트 DRAM 노드 크기, 데몬 우선순위의 공통 기본값은 아직 정하지 않음. 실행마다 직접 지정한다. 게스트 DRAM 노드 크기는 사전에 잰 작업 집합에 맞추거나 모든 VM에 같은 값을 준다.

## 5. 측정 결과 요약

공유 예산과 디스크의 단일 서버 실측은 별도 레인 설정으로 했다. [실측] 56대 조건은 메타데이터 레인 2개, 84대 조건은 3개를 썼다. 설계의 메타데이터 레인 한 개로 가능한 VM 수는 별도로 검증해야 한다. [공유 예산 실측](results/budget-sharing-20261201/) [수용 실측](results/tiers-overnight-20261202/)

**가중 느려짐**은 양쪽에서 끝나고 종료 코드가 같은 명령을 짝지어 계산한다. 비교 조건의 명령 실행 시간과 계층 처리로 늦어진 시작 시간의 합을 DRAM 기준 실행의 같은 명령 시간 합으로 나눈 배수다. 기록된 LLM 대기는 빼고, 다음 명령이 예정 시각보다 늦게 시작한 시간은 넣는다. snapshot은 일반 DRAM VM으로 구현했으므로 각 방식은 같은 VM 구조의 DRAM 기준과 비교한다.

### 공유 DRAM 예산

bud05에서 실제 이미지 [실측] 56대를 600초씩, 조건마다 1회 재생했다. VM들이 쓸 수 있도록 잡은 DRAM 상한은 [가정] 31.5 GiB다. **전통 고정**은 같은 크기의 DRAM 노드를 VM마다 고정하고 HMAT를 켠 Linux tiering에 맡긴다. **전통 비례**는 사전에 잰 상주 메모리 크기에 따라 이 노드를 나눈다. **즉시 반납**은 공유 예산에서 명령이 끝나자마자 이동 가능한 DRAM 페이지를 모두 demotion한다. **대기 후 반납**은 공유 예산에서 대기 길이에 따라 일부부터 demotion한다. 표의 첫 열은 이 조건이고, 둘째 열은 앞에서 정의한 가중 느려짐의 배수다. [공유 예산 실측](results/budget-sharing-20261201/)

| 조건 | 가중 느려짐 (배) |
|---|---:|
| 전통 고정 | [계산] 1.522 |
| 전통 비례 | [계산] 1.251 |
| 즉시 반납 | [계산] 1.146 |
| 대기 후 반납 | [계산] 1.095 |

같은 실행의 평균 호스트 DRAM은 전통 비례에서 [계산] 22.1 GiB, 대기 후 반납에서 [계산] 12.0 GiB였다. 같은 순서로 끝낸 명령은 [실측] 5,825개와 6,022개였다. Pool VM의 DRAM 기준은 [실측] 6,106개였다. 호스트 DRAM 실사용량과 설정한 예산은 따로 센다. [공유 예산 실측](results/budget-sharing-20261201/)

### 디스크 계층과 keep-alive

bud05에서 같은 실제 이미지 구성으로 [실측] 56대를 600초씩 재생했다. DRAM 상한 설정은 [가정] 31.5 GiB다. **CXL만**은 대기 후 반납을 사용한다. **디스크 계층**은 여기에 디스크 저장을 추가한다. **Keep-alive**는 DRAM에서 기다리다 snapshot을 만들며, 설정한 시간이 되기 전에도 DRAM이 부족하면 오래 쉰 VM을 저장한다. **매 대기 snapshot**은 대기가 시작될 때마다 NVMe에 VM을 저장한다. 첫 열은 조건과 완료 실행 횟수, 둘째 열은 가중 느려짐의 배수다. 조건에 붙인 시간은 [가정] 대기 문턱이다. [계층과 keep-alive 실측](results/tiers-overnight-20261202/) [매 대기 snapshot 실측](results/budget-sharing-20261201/)

| 조건과 실행 횟수 | 가중 느려짐 (배) |
|---|---:|
| CXL만, [실측] 2회 | [계산] 1.095~1.109 |
| 디스크 계층, [가정] 60초, DRAM 우선 복원, [실측] 2회 | [계산] 1.100~1.115 |
| 디스크 계층, [가정] 30초, DRAM 우선 복원, [실측] 1회 | [계산] 1.167 |
| 디스크 계층, [가정] 30초, CXL 복원, [실측] 2회 | [계산] 1.298~1.366 |
| Keep-alive, [가정] 60초, [실측] 2회 | [계산] 2.515~2.631 |
| Keep-alive, [가정] 10초, [실측] 1회 | [계산] 4.386 |
| 매 대기 snapshot, 호스트 페이지 캐시 사용, [실측] 1회 | [계산] 41.1 |

[가정] 60초 조건에서 디스크 계층은 CXL에 VM이 들어가는 동안 드물게 동작했다. Keep-alive는 복원할 DRAM 자리를 기다렸고, 설정한 상한을 잠깐 넘기도 했다. 매 대기 snapshot에서는 NVMe가 포화했고, 짝지은 명령은 DRAM 기준 명령 시간의 [계산] 약 20%를 차지했다. 이 수치는 Substrate의 벤치마크처럼 매 대기에 저장한 경우다. [계층과 keep-alive 실측](results/tiers-overnight-20261202/) [매 대기 snapshot 실측](results/budget-sharing-20261201/)

### 수용과 보호

- DRAM 상한 설정을 유지한 채 더 많은 VM을 수용했다. [실측] 84대에서 데몬 우선순위를 높인 두 실행은 56대 디스크 없는 기준 1회보다 [계산] 47~49% 많은 명령을 끝냈다. 느려짐은 [계산] 1.997~2.153배였다. CXL 몫을 남긴 채 CPU 경쟁과 데몬의 반납 지연이 커졌다. [계층·예산·수용 실측](results/tiers-overnight-20261202/)
- [가정] CXL 몫을 8 GiB로 제한하고 보호를 켜면, 기본 데몬 우선순위의 [실측] 600초 실행 1회에서 VM 실패는 0대였다. 보호를 끈 같은 길이의 [실측] 1회에서는 14대가 멈추거나 종료됐다. 보호를 켠 쪽도 복원할 자리를 기다려 [계산] 4.086배 느렸다. [계층·예산·수용 실측](results/tiers-overnight-20261202/)

### 서버 간 CPU 불균형과 이동 비용

- 실제 이미지 [실측] 149대를 DRAM만으로 두 서버에서 900초간 1회 재생했다. 초당 바쁜 코어와 실행을 기다린 vCPU 시간을 합쳐 코어 수요를 계산했다. 수요가 서버당 [가정] 32코어를 넘은 시간은 [계산] 서버별 14.0%와 22.7%였다. 두 서버가 동시에 넘은 시간은 [계산] 29초였다. [CPU 불균형 실측](results/wide-burst-vcpu8-20261130/)
- 실제 이미지 [실측] 64대를 template에서 복원한 뒤 두 서버에서 1회 실행해 262번 강제로 옮겼다. 출발 VM이 멈춘 뒤 도착 서버가 재개를 요청하기까지의 중앙값은 두 서버 시계의 오차를 반영해 [계산] 5.590~6.150 ms였다. 이 값은 강제 이동 메커니즘의 정지 구간이다. 자동 이동으로 줄인 CPU 불균형과 이동을 결정한 뒤 재개까지의 비용은 각각 따로 재야 한다. [강제 이동 실측](results/overnight-20261130/)

## 6. 남은 일

**구현**

- 이동하는 VM의 DRAM 예산을 출발 서버에서 반납하고 도착 서버에서 받는 경로를 두 서버에서 검증한다. 디스크 계층과 cross-node context switch를 함께 쓰는 실행도 검증한다.
- 첫 이동 직후의 드문 게스트 손상, 디스크 복원 뒤의 직렬 콘솔 무응답, 게스트 초기화 스크립트의 산술 오류 원인을 확인한다. 활성 네트워크 연결과 쓰기 가능한 디스크 상태를 유지하며 이동하는 경로는 아직 구현되지 않았다.
- VM 수용 계획에 잡는 디스크 공간을 실제 사용과 맞춘다. 디스크 계층의 가치는 CXL이 모자라는 조건에서 반복해 잰다.

**정책과 평가**

- 디스크 대기 문턱, DRAM 노드 크기, 데몬 우선순위를 고르고, 같은 느려짐 한도에서 keep-alive가 수용한 VM 수와 비교한다. 압축도 동일한 예산의 비교 대상으로 잰다.
- 최근 CPU 수요와 대기 중인 명령을 관찰해 어느 VM을 언제 옮길지 결정한다. VM 수 차이, 같은 VM 수의 CPU 차이, 같은 예상 메모리의 CPU 차이에서 이동 효과를 각각 실측한다. 이동을 끈 경우와 EPT를 복원 시 다시 채우는 경우를 비교한다.

## 7. 관련 연구

- [문헌] **FM²와 PAVE(ATC ’26)**가 가장 가깝다. FM²는 VM 메모리 복제본을 CXL pool에 유지해 이동하고, 도착 후 로컬 DRAM으로 복사한다. 우리 방식은 대기 중인 VM의 메모리를 CXL에 두고 이동 뒤에도 그 자리에서 읽는다. PAVE는 중첩 microVM을 복원할 때 쓸 EPT를 미리 만든다. 우리는 같은 VM이 실행 중에 쓴 EPT를 재사용한다. [FM²](https://doi.org/10.1145/3828523.3857062) [PAVE](https://doi.org/10.1145/3828523.3857031) [ATC 채택 목록](https://atc.sigops.org/2026/accepted.html)
- [문헌] **Demeter(SOSP ’25)**는 페이지 접근 추적과 tiering을 게스트에 맡기고 계층별 balloon으로 용량을 조절한다. 우리 방식은 게스트의 계층 관리에 명령 경계와 호스트 공유 DRAM 예산을 더한다. [Demeter](https://scholar.nycu.edu.tw/en/publications/demeter-a-scalable-and-elastic-tiered-memory-solution-for-virtual/)
- [문헌] **Agent Substrate와 DSec**은 각각 sandbox의 snapshot 저장·복원과 고밀도 운영을 위한 메모리 공유·회수를 보여 준다. **TrEnv**는 서버리스 실행 환경을 공유하고, **Aquifer**는 CXL과 RDMA를 조합한 pool에서 기존 microVM snapshot을 제공한다. [Agent Substrate](https://github.com/agent-substrate/substrate) [DSec](https://arxiv.org/html/2609.22978) [TrEnv](https://madsys.cs.tsinghua.edu.cn/publication/trenv-transparently-share-serverless-execution-environments-across-different-functions-and-nodes/) [Aquifer](https://arxiv.org/abs/2606.24079)
- [문헌] **FragVisor와 GiantVM**은 여러 물리 서버의 자원을 한 VM에 제공하는 분산 하이퍼바이저다. **Pond**는 여러 서버의 메모리 수요를 공용 CXL pool로 받고, **Sandpiper**는 과부하를 보고 VM을 옮긴다. [FragVisor](https://ssrg.ece.vt.edu/papers/eurosys23.pdf) [GiantVM](https://github.com/GiantVM/giantvm.github.io) [Pond](https://www.microsoft.com/en-us/research/publication/pond-cxl-based-memory-pooling-systems-for-cloud-platforms/) [Sandpiper](https://www.usenix.org/conference/nsdi-07/black-box-and-gray-box-strategies-virtual-machine-migration)

## 8. 서버와 실행 규칙

- 기본 작업 서버는 bud05다. 호스트 작업은 [가정] NUMA node 0에 붙인다(`numactl --cpunodebind=0 --membind=0`). 두 서버 실험도 bud05와 bud04에서 같은 번호의 노드를 쓴다. VM은 이 CPU 범위에서 실행하고 공유 CXL을 별도로 매핑한다.
- 실장비 재생은 원래 이미지에서 기록한 명령으로 한다. VM은 template에서 복원하고, 고정 동시성 실험에서는 끝난 세션의 자리를 바로 채운다. 계획과 실행 시간을 먼저 공유하고, 공용 장비의 실행 잠금을 지킨다. DCD 용량 변경은 사용자 승인 뒤에 한다.
- Firecracker에서 게스트 HMAT를 켜고 demotion과 promotion이 실제로 일어나는지 확인한 뒤 tiering을 비교한다. 결과에는 실행 수, VM 수, 예산과 실사용량, 짝지은 명령 범위, 실패 여부를 함께 적는다.

## 9. 자료 위치

- [결과 색인](results/)에서 각 결과 폴더와 장비 원자료 위치를 찾는다. [저장소 README](../README.md)와 [실행 안내](../scripts/README.md)에서 빌드와 실행 경로를 확인한다.
- 분석은 [가중 느려짐](../analysis/wslow.py), [디스크 계층](../analysis/tierreport.py), [snapshot](../analysis/snapreport.py)을 참고한다.
