# 실제 상용 서버에서도 메모리가 먼저 막히나 (2026-11-25)

질문(사용자, 11-25, 원문)
- "메모리가 먼저 막힌다 라는 주장이 실제 고성능 고밀도의 서버에서도 그대로 적용될까?"
- 이어서: "계산으로만 단정하지말고 실제 commercial한 주장이랑 그런 시스템을 찾아봐 core당 몇 GB인지"

이 문서는 새로 재지 않았다.
- 상용 시스템이 직접 밝힌 host 사양과 주장을 원문에서 확인해 모았다 [문헌]. 운영자 blog, 공식 문서, 운영자 논문, 제품 발표다.
- 원문이 CPU와 메모리를 따로 적은 경우에만 나눠서 코어당 GB를 냈고, (나눔)으로 표시했다.
- 그것을 우리 실측의 교차점(11-19 microVM)과 맞대었다.
- 원문 사본은 이 세션 scratchpad의 `commercial-a/b/c/`, `dram-sources/`에 있다(repo 밖).

## 0. 답

**"메모리가 먼저 막힌다"는 업계가 실제로 하는 주장이다. 다만 그 대부분은 요청한 메모리를 예약해서 막히는 경우다. 실제 쓰는 메모리로 받으면(overcommit, 우리 전제) 결론은 workload와 host의 코어당 GB에 달려 있다.**

1. **실제 host의 코어당 GB는 생각보다 넓게 퍼져 있다** [문헌, 일부 (나눔)].

   | 쓰임 | 물리 코어당 GB | 예 |
   |---|---|---|
   | sandbox·serverless 운영자 | 4~8 | Cloudflare Gen 12·13 4 GB(직접 밝힘), DSec 시험 노드 8, Sandman·VenusRL·AWS RL 글 vCPU당 4 GiB |
   | 범용 VM host | 10~12 | Azure Dedicated Host 최근 세대 |
   | 같은 host를 계열별로 | 3~15 | Google sole-tenant node |
   | bare metal 임대 | 12~16 / 2.7부터 | Oracle 12~16, Hetzner·OVH 기본 구성 2.7부터 |

2. **메모리가 먼저 막힌다고 운영자가 직접 쓴다.**
   - sandbox: Amazon Sandman, VenusRL, Railway, DeepSeek DSec.
   - 범용 VM: VMware/Broadcom, Lenovo, Meta(서버의 43.7%가 메모리로 막힘).
3. **그런데 sandbox 쪽 주장 대부분은 요청량 기준이다.**
   - Sandman은 sandbox마다 2 vCPU, 8 GiB를 예약해 "메모리로 21개, CPU로 46개"다. 실제 사용은 요청 CPU의 10.5%, 요청 메모리의 1.9%였다.
   - VenusRL도 메모리 예약이 노드를 100개에서 막는데, 실제 메모리 사용은 노드의 약 8%다.
   - 업계의 첫 대응은 그래서 overcommit과 tiering이다(VMware NVMe tiering, Red Hat overcommit, Meta TMO).
4. **실제 사용량 기준(overcommit)에서도 메모리가 막는다는 운영자 진술이 하나 있다.** DSec이다. "Under high-density overcommit, these resident costs directly limit cluster capacity". 우리 실측(11-19)도 같은 쪽이다.
   - 물리 코어당 DRAM이 아래보다 적으면 메모리가 먼저 막힌다: SWE 5~6 GiB, code interpreter 10~11 GiB, RL 14~24 GiB. 조건은 vCPU 1개, 줄이기 없음이다.
   - sandbox 운영자의 실제 host(4~8 GB/코어)에서는 RL과 code interpreter는 메모리가 먼저다. SWE는 4 GB에서 메모리, 8 GB에서 CPU가 먼저다.
5. **반대 증거도 있다.**
   - AWS RL 글은 vCPU당 4 GiB에서 "every workload we tested remained vCPU-bound"라고 쓴다. 단 guest마다 128 MiB이고 모두 동시에 바쁜 시험이다.
   - Daytona CEO는 "The most expensive thing are CPU"라고 말했다.
   - AMD는 2026년 blog에서 메모리를 과하게 다는 것을 "costly liability"라고 쓴다.
6. **고성능·고밀도 쪽 추세는 메모리를 아끼는 방향이다.**
   - AMD는 코어당 대역폭이 "flat-to-down"이라고 표로 밝힌다.
   - DRAM 계약가가 1Q26에 93~98% 올랐다(TrendForce).
   - Cloudflare는 192코어 Gen 13에서도 코어당 4 GB를 지켰다.
   - Azure와 Alibaba가 CXL 메모리를 preview·canary로 내놓았다.

## 1. 상용 host의 실제 사양 [문헌]

**sandbox·serverless·agent RL 운영자**

| 시스템 | host | 코어당 GB | sandbox 수·크기 | 출처 |
|---|---|---|---|---|
| DeepSeek DSec(arXiv 2609.22978, 2026-09) | 시험 microVM 노드 "AMD EPYC 9655 … 2 sockets × 96 cores × 2 SMT threads", "1.5 TB of DRAM". 운영 단위 "nearly 160 CPU nodes with 30K cores", "∼250 TB of DRAM" | 8(나눔), 운영 약 8.3(나눔) | 노드당 "up to 800 microVMs or 3,200 containers" | [PDF](https://arxiv.org/pdf/2609.22978) |
| Amazon Sandman(arXiv 2610.39711v2, 2026-10) | "378 such nodes, each with 96 vCPUs … c5d, m5d, m6id and m8id". 비교 실행 "m8id.24xlarge nodes (96 vCPU, 384 GiB …)" | vCPU당 4 GiB(나눔) | 기본 "2 vCPUs and 8 GiB" | [PDF](https://arxiv.org/pdf/2610.39711) |
| AWS Compute Blog, Firecracker RL(2026-10-09) | m8i/m8a/m8g.metal-48xl. "M-series … 4 GiB of memory per vCPU" | vCPU당 4 GiB(밝힘) | 45~135 microVM, guest 128 MiB | [blog](https://aws.amazon.com/blogs/compute/scaling-rl-rollouts-with-firecracker-on-amazon-ec2-metal/) |
| VenusRL(arXiv 2610.03286, 2026-10) | "128 vCPUs", "512 GiB RAM, 400 GiB for sandboxes" | vCPU당 4 GiB(나눔) | "2 vCPU/4 GB per sandbox", 메모리가 100개에서 막음 | arXiv 2610.03286 |
| Cloudflare Gen 12(2024-09) | EPYC 9684X 96코어, 384 GB DDR5 | **4(밝힘)**: "the optimal memory-to-core ratio is 4 GB per CPU core… validated in production" | Workers 서버 | [blog](https://blog.cloudflare.com/gen-12-servers) |
| Cloudflare Gen 13(2026) | EPYC 9965 192코어, 768 GB(12 × 64 GB) | **4(밝힘)**: "maintains the proven 4 GB/core ratio" | | [blog](https://blog.cloudflare.com/gen13-config) |
| Cloudflare Gen 11(2021) | EPYC 7713 64코어, 384 GB | 약 6(밝힘). "the 512GB configuration did not provide a performance boost to justify the extra cost" | | [blog](https://blog.cloudflare.com/the-epyc-journey-continues-to-milan-in-cloudflares-11th-generation-edge-server/) |
| Firecracker 논문(NSDI'20) | 시험 host Xeon 8175M ×2(48코어), 384 GB | 8(나눔) | Lambda worker는 "hundreds or thousands of MicroVMs" | [PDF](https://www.usenix.org/system/files/nsdi20-paper-agache.pdf) |
| Fly.io(2020 blog) | "AMD EPYC CPUs, 24-32 cores", "256GB of RAM" | 8~10.7(나눔) | 2022: "thousands of micro-VMs on a single server" | Fly.io blog |
| Railway Metal(2026-06) | Gen 1 "terabytes of DDR4 and modest CPU" → Gen 2 96코어 Zen 5c | 내부 CPU:RAM 수요 비가 "1:20 toward 1:8"로 옮김 | | Railway blog |
| Alibaba/Qwen MegaFlow(arXiv 2601.07526) | ecs.re6.52xlarge "208-core", "3TB" | 14.8(나눔) | 인스턴스당 동시 50 task | arXiv 2601.07526 |

**범용 서버와 bare metal**

| 운영자 | 구성 | 물리 코어당 GB | 출처 |
|---|---|---|---|
| Azure Dedicated Host | Dsv5/Dasv5 64코어 768 GiB, Dasv6 80코어 768 GiB, Dsv6 96코어 1,024 GiB, 오래된 Dsv3 40코어 256 GiB, Fsv2 48코어 144 GiB | 12.0 / 9.6 / 10.7 / 6.4 / 3.0(나눔) | [Azure docs](https://learn.microsoft.com/en-us/azure/virtual-machines/dedicated-hosts/general-purpose-skus) |
| Azure Pond 운영 서버(ASPLOS'23) | "two AMD EPYC 7452 sockets with each 512GB" | 16(나눔, 코어 수는 다른 문서) | [arXiv 2203.00241](https://arxiv.org/pdf/2203.00241) |
| Google sole-tenant | c4d 256코어 720/1,488/3,024 GB, c3 112코어 352/704/1,408 GB | 2.8~12.6(나눔). 같은 host를 1:2, 1:4, 1:8(vCPU:GB)로 판다 | [GCP docs](https://docs.cloud.google.com/compute/docs/nodes/sole-tenant-nodes) |
| Oracle OCI bare metal | E5.192 192코어 2,304 GB, E6.256 256코어 3,072 GB | 12(나눔) | [OCI shapes](https://docs.oracle.com/iaas/Content/Compute/References/computeshapes.htm) |
| Meta MemServer(Vistara, ISCA'26) | AMD Turin 158코어, 768 GB DDR5 + CXL 256 GB | 4.9 local, 6.5 합계(나눔) | [PDF](https://aisystemcodesign.github.io/papers/isca26/vistara_camera_ready.pdf) |
| Hetzner AX162 | EPYC 9454P 48코어, 128~512 GB | 2.7~10.7(나눔) | Hetzner docs |
| AWS 인스턴스 | c/m/r = vCPU당 2/4/8 GiB. c7i 등 Intel은 vCPU = thread, c7a·Graviton은 vCPU = 코어 | 물리 코어당 2~16 | [AWS docs](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html) |

## 2. "메모리가 먼저 막힌다"는 주장과 그 반대 [문헌]

**sandbox 운영자**
- Sandman(Amazon)
  - "At 2 vCPUs and 8 GiB per sandbox, a c5d node fits 21 sandboxes by memory but 46 by CPU."
  - 실제 사용량: "CPU use averaged 10.5% of requested CPU and memory use averaged 1.9% of requested memory."
- VenusRL
  - "Memory, not CPU or network, is the deployment bottleneck. … memory caps the node at 100 sandboxes while CPU is only 1.56x oversubscribed."
  - 실제 사용량: "sandbox memory usage on a physical node remains only around 8% on average."
- DSec(DeepSeek)
  - 메모리: "Under high-density overcommit, these resident costs directly limit cluster capacity, so memory sharing and reclamation become important platform requirements."
  - CPU: "approximately 90% of both container and microVM sandboxes use no more than 5% of their requested CPU capacity on average."
- Railway
  - Gen 1 site들은 "nearly always constrained on memory, not CPU"였다.
  - 지금도 "RAM is still the most contended"라고 쓴다.
- Gitpod/Ona: "RAM is one of the more expensive resources, hence the desire to overbook memory."
- Vercel Sandbox: "Each vCPU includes 2 GB of memory". 메모리는 노는 시간에도 과금한다. 비용 예시는 "10% CPU utilization, reflecting time spent waiting for LLM calls"를 가정한다.

**범용 VM·서버**
- Meta(Vistara, ISCA'26)
  - 규모: "43.7% of all servers are fundamentally limited by the amount of available memory."
  - 결과: 메모리로 막힌 job이 64 GB SKU에서 CPU의 "25–40%"를 놀린다.
- VMware/Broadcom(2025-06)
  - 메모리 병목: "memory is a bottleneck for most customers, and especially when there is available CPU capacity". 또 "Customers find that CPU utilizations are low due to memory bottlenecks".
  - 실제 사용량: 한 고객의 실제 활성 메모리는 "just 5–6%"였다.
  - DRAM 몫: 서버 비용의 "30% to 70%"다.
- Lenovo Press LP2518(2026-08)
  - "CPU resources in existing servers often remain underutilized due to memory constraints".
  - NVMe tiering으로 "run twice the virtual machines per node"라고 쓴다.
- Red Hat(2026-10): "many virtualized workloads actively utilize only about 20% of allocated virtual RAM".
- Firecracker(NSDI'20)
  - 비용: "Memory makes up roughly 40% of the capital cost of typical modern server designs".
  - oversubscription: 메모리와 CPU를 "as high as 10x"로 운영한다.

**반대 쪽**
- AWS Firecracker RL 글
  - "At this memory-to-vCPU ratio, every workload we tested remained vCPU-bound. We exhausted vCPUs before memory." 메모리가 더 필요하면 "the bottleneck shifts from vCPUs to memory"라고 덧붙인다.
  - 시험은 guest 128 MiB이고 모두 동시에 바쁜 조건이다.
- Daytona CEO(Latent Space, 2026-05): "The most expensive thing are CPU." 이어서 "Then it's RAM, then it's disk". host 사양은 밝히지 않았다.
- AMD blog(2026-07): "memory scarcity and rising prices have turned overprovisioning from a convenient safety margin into a costly liability". 메모리를 줄여 맞추라는 쪽이다.
- Astera Labs 발표(2023): "RAM per Core is roughly the same."

## 3. 고성능·고밀도의 방향과 CXL 상용화 [문헌]

| 출처 | 내용 |
|---|---|
| AMD 백서, EPYC 9006 메모리 대역폭(2026-11) | "per-socket core counts have grown faster than per-socket memory bandwidth, so the bandwidth available per core has generally trended flat-to-down". 코어당 대역폭은 7001(32코어) 약 5.3 GB/s, 9005(192코어) 약 3.2 GB/s, 9006(256코어) 약 4.0 GB/s(DDR5-8000)다 |
| TrendForce | 일반 DRAM 계약가 4Q25 +45~50%, 1Q26 +93~98%(실제). 3Q26 사는 쪽이 "from 96 GB and 128 GB modules toward 32 GB and 64 GB"로 옮김. 4Q26 "Server DRAM is therefore expected to remain undersupplied" |
| Lenovo Press LP2518 | "server DRAM prices rose more than 90 percent quarter over quarter in early 2026" |
| Cloudflare Gen 13 | 192코어 EPYC 9965에 64 GB DIMM 12개(768 GB). 코어당 4 GB 유지 |
| Azure | CXL 메모리를 M-series VM에 private preview로 냈다(2025-11, Astera Leo). Mv4(Ignite 2026 preview)에서 "Even with half of the DRAM replaced by CXL memory … within approximately 4% of an all-DRAM configuration"이라고 쓴다 |
| Alibaba PolarDB | CXL 메모리 확장은 "at 30–50% lower cost per gigabyte than local DRAM"이고 아직 "canary release"다. PolarCXLMem은 "memory pooling at a 10 TB scale"로 배치되었다 |
| Samsung CMM-D, SK hynix CMM-DDR5 | 서버 메모리 용량 "up to 50%" 증가(제조사 시험) |
| Liqid | "share up to 100TB of memory across 32 servers", "eliminating the waste of stranded or overprovisioned DRAM"(마케팅) |

## 4. 맞대기: 실제 host × 우리 교차점

교차점은 11-19 microVM 실측이다(vCPU 1개, 기록된 LLM 대기). 물리 코어당 DRAM이 이보다 적으면 메모리가 먼저 막힌다.

| 조건 | SWE | code interpreter | RL |
|---|---|---|---|
| 줄이기 없음 [실측] | 5~6 GiB | 10~11 | 14~24 |
| 압축만 [계산] | 3.7~4.6 | 8.6~9.2 | 7~13 |
| 압축 + 같은 내용 합치기 [계산, 상한] | 1.5~1.9 | 2.3~2.4 | 3~5 |

M = 메모리가 먼저, C = CPU가 먼저, ~ = 범위 안이다.

| 실제 host | 물리 코어당 | SWE | CI | RL | 줄이기를 다 쓰면 SWE / CI / RL |
|---|---|---|---|---|---|
| Cloudflare Gen 12·13 | 4 GB | M | M | M | C / C / ~ |
| DSec 시험 노드, Sandman m8id, AWS RL 글 m8i, VenusRL(vCPU가 thread일 때) | 약 8 | C | M | M | C / C / C |
| Azure 범용 host | 10~12 | C | ~ | M | C / C / C |
| Oracle bare metal, Azure Pond 서버 | 12~16 | C | C | ~ | C / C / C |

- 실제 sandbox 운영자의 host는 약 8 GB/코어 쪽이다. 거기서 실제 사용량으로 받으면 가벼운 sandbox(RL, code interpreter)는 메모리가 먼저 막힌다. 무거운 SWE는 CPU가 먼저 막힌다.
- 데스크톱 VM은 바쁜 코어당 17 GiB라 16 GB host에서도 메모리가 먼저다[실측 11-22].
- 압축·합치기를 다 쓰면 거의 모든 host에서 CPU가 먼저다. 다만 이 값은 상한 계산이다. 실측(zswap·KSM 켜기)은 아직이다.

## 5. 이 연구에 주는 뜻

1. **"메모리가 먼저 막힌다"를 업계 사실로 인용할 수 있다.** 단 정확히 써야 한다.
   - sandbox 운영자 대부분은 요청량으로 예약해 메모리가 막힌다(Sandman, VenusRL).
   - 실제 사용량 기준으로도 막힌다는 운영자 진술은 DSec이다.
   - 범용 서버에서는 Meta가 서버의 43.7%라고 밝힌다.
2. **우리 전제(실제 사용량으로 받기)에서는 workload가 가볍고 host가 4~8 GB/코어일 때 선다.** 무거운 SWE(vCPU 1개)는 8 GB host에서 CPU가 먼저다. 그래서 "메모리 다음은 CPU"라는 두 단계 이야기는 SWE 같은 sandbox에서 먼저 2단계로 넘어간다.
3. **가장 큰 경쟁자는 CXL이 아니라 overcommit과 tiering이다.** 업계도 먼저 그것을 쓴다(VMware NVMe tiering, Red Hat, Meta TMO, Firecracker 10배 oversubscription). CXL 쪽 상용 주장은 "DRAM보다 GB당 싸게 용량을 더한다"다. Alibaba는 30~50% 싸다고 쓰고, Azure는 DRAM 절반을 CXL로 바꿔도 4% 안이라고 쓴다.
4. **남은 확인**
   - zswap·KSM을 켠 microVM 채우기. host 설정 변경이라 사용자 승인이 필요하다.
   - vCPU 2·4개 SWE.

## 6. 확인하지 못한 것

- AWS Lambda 운영 worker 사양(논문 두 편 모두 밝히지 않음), E2B·Modal·Vercel·Daytona·Cloudflare Containers의 host 사양.
- Google Cloud·AWS의 CXL VM 발표: 찾지 못했다.
- Micron 백서의 코어당 GB(검색 요약에만 보였다), Marvell Structera 발표문: 열지 못했다.
- Meta Bergamo/Genoa 계산 노드의 RAM, Google·Alibaba trace의 실제 메모리: trace는 0~1로 정규화되어 있다.
- 2DPC 때의 DIMM 속도: 1차 출처를 찾지 못했다.
