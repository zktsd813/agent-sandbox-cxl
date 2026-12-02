# node 0 크기 규칙: 쉬운 설명 (2026-11-25)

같은 디렉터리 [README.md](README.md)의 결과를 처음 보는 사람이 읽을 수 있게 풀어 쓴 것이다. 숫자는 모두 README에서 왔다. [실측]은 VM에서 잰 값, [계산]은 잰 값을 다시 묶어 센 값이다.

## 1. 무엇을 알고 싶었나

변동이 큰 VM은 메모리를 두 곳에 나눠 둔다.

- **node 0 = DRAM.** 빠르다. 대신 VM을 다른 노드로 옮길 때마다 복사해야 한다.
- **node 1 = CXL.** pool에 그대로 있어 옮길 때 복사하지 않는다. 대신 접근이 느리다(bud05 DCD, 지연 661 ns, 대역폭 10 GB/s).

node 1을 키우면 옮길 때 복사할 양이 줄고, 한 서버에 올릴 VM도 는다. 대신 node 1의 메모리를 쓰는 명령은 느려진다. 이렇게 느려지는 정도가 **tax**다.

질문: **node 1을 얼마나 키워도 명령이 별로 느려지지 않나?**

## 2. 어떻게 쟀나

- VM 안의 Linux는 메모리를 두 NUMA node로 본다. 새 메모리는 먼저 node 0에서 받고, node 0이 차면 node 1에서 받는다. guest의 `numa_balancing=2`(memory tiering)가 자주 쓰는 page를 node 0으로 올리고 식은 page를 node 1로 내린다.
- 기록된 agent trace를 VM 안에서 그대로 다시 돌렸다. 같은 trace를 전부 DRAM인 VM과 node 0 크기를 바꾼 VM에서 돌리고, 명령마다 시간을 비교했다.
- workload는 10개다. Python RL(zarr), 코드 인터프리터, 그리고 Java·Rust·C++·Go·npm build가 있는 SWE repo들이다. 모두 169회, 명령 13,340개다 [실측].
- **무거운 명령**은 전부 DRAM일 때 CPU를 1초 이상 쓴 명령이다(build, test). CPU 시간 대부분이 여기서 나온다.
- tax는 CPU 가중으로 본다. CPU를 많이 쓰는 명령이 그만큼 더 무겁게 들어간다.

## 3. 결론 1: "node 1 비중"이 아니라 "node 0의 크기"가 tax를 정한다

node 1 비중이 똑같이 75%인 두 VM을 보면 알 수 있다 [실측].

| | VM 크기 | node 0 | 무거운 명령이 쓰는 메모리 | 무거운 명령 tax |
|---|---|---|---|---|
| zarr (Python RL) | 2 GiB | 512 MiB | 약 400 MiB | +0.5% |
| druid (Java build) | 5.5 GiB | 1.4 GiB | 약 2.6 GiB | +11.5% |

비중은 같은데 tax는 20배 넘게 차이 난다. 무거운 명령이 쓰는 메모리가 node 0에 다 들어가느냐가 차이를 만든다. zarr의 pytest는 400 MiB를 쓰므로 512 MiB에 들어간다. druid의 mvn은 2.6 GiB를 쓰므로 1.4 GiB에 다 들어가지 못하고, 넘친 만큼이 CXL에서 돈다.

비유하면 node 0은 책상, node 1은 창고다. 지금 하는 일에 필요한 물건이 책상에 다 올라가면 창고가 아무리 커도 상관없다. 책상이 모자라면 창고를 오가야 해서 느려진다.

## 4. 결론 2: 명령마다 계산하는 규칙

명령마다 다음 값을 본다.

> **(그 명령이 전부 DRAM일 때 쓴 메모리) ÷ (node 0 크기)**

"쓴 메모리"는 그 명령 동안 guest의 anon과 page cache를 합한 값의 최대치다.

- **anon**: 프로그램이 직접 잡는 메모리다(Java heap, 컴파일러의 작업 메모리).
- **page cache**: 커널이 파일 내용을 메모리에 들고 있는 것이다. build는 앞에서 만든 산출물과 jar를 다시 읽는다. 이 내용이 CXL에 있으면 읽기가 느리다.

무거운 명령 262개를 이 값으로 묶었다 [계산].

| 값 | 뜻 | CPU 가중 tax |
|---|---|---|
| 1 이하 | node 0에 다 들어감 | +0.2~0.8% (사실상 0) |
| 1~1.5 | 조금 넘침 | +6% |
| 1.5~2 | | +14% |
| 2~3 | 절반 이상이 CXL | +18% |
| 3~5 | | +27% |
| 5 초과 | 대부분이 CXL | +50% |

druid 하나를 node 0 크기만 바꿔 가며 보면 이렇다. 무거운 명령의 사용량은 약 2.6 GiB다 [실측].

| node 0 | 값 | tax |
|---|---|---|
| 2.75 GiB | 0.95 | +0.1% |
| 1.4 GiB | 1.9 | +11.5% |
| 563 MiB | 4.6 | +32% |
| 128 MiB | 20 | +56% |

주의할 점:
- anon만 세면 규칙이 흐려진다. 값이 0.5~1인데도 +7.8%가 나온다. 다시 읽는 page cache도 node 0에 있어야 하기 때문이다.
- 반대로 다시 읽지 않는 page cache는 세지 않아도 된다. tokio는 page cache가 7.4 GiB였지만 대부분 다시 읽지 않아서, node 0 2 GiB로도 +1.9%였다. 정확히는 "다시 쓰는 메모리"가 들어가야 한다.

## 5. workload마다 필요한 node 0

무거운 명령 tax를 5% 이하로 두는 가장 작은 node 0이다(잰 크기 중에서) [실측].

| workload | 무거운 명령 | 필요한 node 0 | node 1 비중 |
|---|---|---|---|
| Python RL (zarr) | pytest | 128 MiB | 94% |
| 코드 인터프리터 | Python cell | 256 MiB | 75% |
| lombok | ant build | 512 MiB | 75% |
| bat | cargo build | 1 GiB | 50% |
| fmt | C++ make | 1.5 GiB | 50% |
| preact, tokio | npm, cargo | 2 GiB | 75% |
| hugo | go test | 2.25 GiB | 50% |
| druid | mvn | 2.75 GiB | 50% |
| lucene | gradle | 3.75 GiB | 50% |

- Python 쪽은 한 명령이 새로 잡는 메모리가 수십~수백 MiB라 node 0이 아주 작아도 된다.
- 컴파일과 build는 한 명령이 1~4 GiB를 잡으니 node 0도 그만큼 필요하다.
- 이 크기에서 node 0을 절반으로 줄이면 tax가 +9~33%로 뛴다.
- node 1 비중은 VM을 얼마나 크게 잡았느냐에 따라 달라진다. 기준은 node 0의 절대 크기다.

## 6. 느려지는 원인은 CXL 지연이다

node 0이 모자라면 Linux가 page를 node 0과 node 1 사이로 계속 옮긴다. 느려지는 원인이 "CXL이 느려서"인지 "page를 옮기는 작업 때문"인지 따로 확인했다.

node 1을 CXL이 아니라 host DRAM에 두었다. VM 입장에서는 node가 여전히 둘이라 page 이동이 똑같이 일어난다(hint fault 140만 번). 그래도 tax는 −0.8~+0.4%였다 [실측]. 따라서 page 이동 비용은 거의 없고, tax는 CXL에 직접 접근하는 느림에서 온다.

tiering(`numa_balancing=2`)은 중간 크기에서만 돕는다. node 0이 무거운 명령 사용량의 0.2~0.3배일 때 tax를 8~24%p 줄였다(lucene +48% → +24%). node 0이 128 MiB처럼 아주 작으면 올릴 자리가 없어 소용없다 [실측].

## 7. turn 끝 demotion과의 관계

node 0이 충분히 커도 넘치는 경우가 하나 있다. 앞 명령이 남긴 page cache가 node 0을 차지하고 있을 때다. 예를 들어 bat 재build는 시작할 때 앞 build의 page cache 596 MiB가 node 0에 있어서 새 할당이 CXL로 갔다.

- turn 끝 demotion(그 turn에 접근되지 않은 node 0 page를 대기 중에 CXL로 내림)은 이 경우만 고친다. bat 재build는 +35%에서 +3~13%가 됐다 [실측].
- 명령 하나가 node 0보다 큰 경우는 turn 끝에 아무리 비워도 고칠 수 없다(druid test, bat 첫 build).
- 매 turn 하면 다음 build가 다시 읽을 산출물까지 내려간다. 무거운 명령이 끝날 때만 하는 쪽이 가장 안전했다.

## 8. 설계에 주는 뜻

- **node 0 크기 = 그 sandbox의 무거운 명령 하나가 다시 쓰는 최대 메모리.** guest NUMA 구성은 부팅 때 고정되므로, VM을 만들 때 repo나 task 종류로 정한다.
- **sandbox 종류마다 node 1을 키울 수 있는 정도가 다르다.** Python RL과 코드 인터프리터는 75~94%를 CXL에 둘 수 있다. build가 무거운 SWE는 50% 안팎이다.
- **hand-off 비용과 바로 이어진다.** 옮길 때 복사하는 것은 node 0뿐이다. Python RL은 128 MiB, 무거운 SWE는 1~4 GiB다.
- **남은 것**: desktop VM은 guest kernel 6.5가 CPU 없는 node를 tiering하지 못해 빠졌다. Terminal-Bench는 이 서버에 trace가 없어 빠졌다.
