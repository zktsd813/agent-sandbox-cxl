# 배치 쏠림의 원인과 배치 뒤 교정 (2026-11-25)

**질문(사용자, 11-25).** 업계도 locality를 쓸 때 쏠림을 막는 것을 핵심으로 삼는다. 그러면 hand-off가 필요한 것 아닌가? 쏠림의 근본 원인은 무엇인가? 메모리로 퍼뜨리면 CPU가 쏠린다고 예전에 보지 않았나?

출처는 조사 subagent가 원문(논문 PDF, 공식 문서, commit을 고정한 코드)을 열어 확인한 것만 [문헌]으로 적었다. 받은 파일은 실행하지 않았다. 우리 수치는 [`bigvm-20261125`](../bigvm-20261125/README.md) 3절(v5), [`placement-imbalance-20261119`](../placement-imbalance-20261119/README.md), [`placement-policy-20261125`](../placement-policy-20261125/README.md)에서 왔다.

## 답

1. **쏠림의 원인은 두 무리다.**
   - **배치 규칙으로 줄일 수 있는 것**: 인기 있는 키, 함께 도착하는 일, 낡거나 안 보이는 정보. 무작위 d개 선택, 부하 상한, 최근 배치 벌점, 새 인스턴스 사용량 추정으로 줄인다. 대신 locality를 잃는다.
   - **배치 뒤에만 고칠 수 있는 것**: 요청량과 실제 사용량의 차이, 수명 중 사용량 변화(단계), 메모리처럼 묶는 자원 하나로만 맞춘 배치. 배치 순간에 정보가 없다.
   - hand-off의 근거가 되는 것은 뒤쪽 무리뿐이다.
2. **업계도 배치 뒤 교정을 한다. 다만 모두 분 단위이고, 짧은 spike는 일부러 무시한다.**
   - Kubernetes descheduler는 2~5분 주기다. Koordinator는 5분 평균에 연속 5회 확인을 거친다. VMware DRS는 1~5분 주기이고, 비용-이득 필터를 둔다.
   - 이유는 이동 비용이다. pod를 다시 시작해야 하고, vMotion은 비싸며, 왔다 갔다 옮기는 문제도 있다.
   - DRS 논문은 반응형 교정이 급증에 늦다고 직접 쓴다.
   - 짧은 CPU burst에 대한 운영 쪽 답은 이동이 아니라 노드 안 throttle과 우선순위다(Borg).
   - 실행 중인 sandbox를 노드 사이로 옮긴다는 공개 기록은 E2B, Modal, Lambda에 없다.
3. **메모리로 배치하면 CPU가 쏠린다. 업계와 우리 sim 모두 맞다.**
   - 업계: OpenWhisk는 메모리만 보고 용량을 셈한다. 동시 실행 때 CPU 민감 함수의 P99가 최대 32.6배 올랐다. Tetris는 메모리 기준 slot이 makespan을 45% 넘게 늘렸다 [문헌].
   - 우리 sim(192코어, CPU 90%) [sim]:
     - 작은 SWE microVM: 지금 메모리로 고르면 넘친 CPU 수요가 3.2%, sandbox 수로 고르면 0.01%다.
     - 큰 VM(데스크톱, Android): 메모리가 거의 고정이라 규칙 사이 차이가 0.2%p 안이다.
4. **그래서 빈자리는 "분 단위 교정과 노드 안 QoS 사이"다.** 단계가 바뀌며 생긴 쏠림을 step·명령 단위로 바로잡는 자리다. 빠르고 싼 이동이 이 자리를 노릴 수 있다.
   - 다만 그 크기는 노드 크기, 사용률, VM 폭이 정한다. 192코어에서 잘 퍼뜨리면 0.01~2%, 96코어 이하에서 1~10%다 [sim].
   - 노드 안 QoS로 못 푸는 경우를 보여야 한다. 노드 전체 수요가 용량을 넘는 경우다.

## 원인별 표

| 원인 | 근거 [문헌] | 배치로 고치나 | 우리 데이터 |
|---|---|---|---|
| 인기 있는 locality 키 | Hermes: Azure trace에서 함수 0.6%가 호출의 90%, "hot" 함수 worker가 금방 과부하. OpenWhisk 코드 주석: 무거운 두 workload가 같은 invoker에 오면 cold start가 많아진다 | 일부. 높은 부하에서는 least-loaded로 돌리거나 상한을 둔다. locality를 잃는다 | 해당 없음(우리는 image별 인기 쏠림을 재지 않았다) |
| 관련 작업이 함께 도착 | ACK: 새 pod 묶음이 가장 한가한 노드로 몰리면 "load hotspot". Tencent Crane: 최근 1분 2개, 5분 5개 넘게 받은 노드에 벌점. DRS: VM 640개 동시 부하로 host 16대 과부하 | 일부. 최근 배치 벌점과 분산으로 줄인다. 배치 뒤에 같은 단계로 함께 들어가는 상관은 못 막는다 | GRPO 형제를 모으면 처리량 0.26~0.91배. Android group을 모으면 192코어 CPU 90%에서 5~7% 넘침 [sim] |
| 낡거나 안 보이는 정보 | Mitzenmacher(TPDS 2000): 가장 한가해 보이는 서버로 보내면 성능을 크게 해칠 수 있고, 무작위 2개 중 고르기가 견고하다. Koordinator: 새 pod 사용량을 추정해 넣는다(CPU 85%, 메모리 70%) | 대부분 | SWE를 지금 메모리·CPU로 고르면 192코어 CPU 90%에서 2.5~3.2% 넘침. 수로 고르면 0.01% [sim]. 새 sandbox는 부팅 직후 작게 보인다(11-19) |
| 요청량과 실제 사용량 차이 | Koordinator: kube-scheduler는 실시간 부하도 추정 사용량도 보지 않는다. Borg: best fit는 bursty 부하에 불리. Alibaba trace: 컨테이너 약 60%가 평균 CPU 1% 미만 | 일부. 실제 부하를 보는 스케줄러로 줄인다. 새 인스턴스는 추정뿐이라 남는 오차는 배치 뒤에 고쳐야 한다 | agent sandbox는 무엇을 언제 쓸지 예측할 수 없다는 것이 전제다(11-19 사용자 판단). Terminal-Bench에서 step 전 크기 예측으로 17~31%가 넘친다 [계산] |
| 수명 중 사용량 변화(단계) | descheduler README: 클러스터 상태가 계속 바뀐다. DRS: VM 수요가 시간에 따라 바뀐다. Alibaba: CPU가 처음 4시간 40~50%였다가 떨어진다 | **못 고친다.** 배치 뒤 이동이나 노드 안 QoS로 다룬다 | sandbox CPU는 test·build 명령에 몰린다(11-09). CPU 75%에서 넘친 몫은 거의 다 다른 노드에 빈 CPU가 있었다 [sim] |
| 한 자원만 맞춘 배치 | Tetris: 메모리 기준 slot이 다른 자원을 과할당, makespan 45% 넘게 증가. OpenWhisk: 메모리만 보고 CPU share는 메모리에 비례, CPU 민감 함수 P99 최대 32.6배. DRS는 반대로 CPU를 맞추자 메모리가 흐트러졌다 | 일부. 다차원 packing으로 줄인다. 메모리가 묶는 자원이면 CPU 쏠림은 남는 부산물이다 | 지금 메모리로 고르면 SWE CPU가 쏠리고, 지금 CPU로 고르면 데스크톱 메모리가 넘친다(192코어 6.4%) [sim] |

## 배치 뒤 교정 시스템

| 시스템 | 트리거 | 주기 | 이동 비용 | 보고된 것 |
|---|---|---|---|---|
| Kubernetes descheduler(LowNodeUtilization) | 기본은 실제 사용량이 아니라 requests와 limits | CronJob 2분, Deployment 5분 | evict 후 재시작. 과부하 노드당 한 주기에 pod 하나 | 효과 수치 없음 |
| Koordinator LowNodeLoad / ACK | 실제 사용률 5분 평균이 문턱을 넘을 때. 연속 5회 확인 | 60초(예시)~2분(ACK) | reservation을 잡은 뒤 evict. 노드당 동시 2개, workload마다 5분 제한 | 연속 확인은 "momentary spikes"의 오탐을 막으려는 것. 첫 evict까지 최소 5~10분(조사자 계산) |
| Tencent TKE | 5분 평균 CPU·메모리 문턱 | 정기(수치 없음) | evict. replica 절반 넘게 준비됐을 때만 | 같은 pod가 반복해서 쫓겨날 수 있다고 경고 |
| VMware DRS | 정규화 entitlement 표준편차(구버전), VM 점수(7.0) | 5분 → 1분(7.0) | vMotion. 최근 1시간 최악 경우를 넣은 비용-이득 분석 | 32대에서 vMotion 267회, 불균형 0.1 미만까지 30분. 7.0에서 경합 해소 12분 → 약 5분. 비용-이득 분석이 없던 첫 버전은 VM을 오락가락 옮겼다. "sudden steep increase ... reactive operation can result in undesirably-high latency" |
| OpenStack Watcher | host CPU·RAM이 문턱(기본 25%)을 넘을 때 | 300초 | live migration, 한 번에 VM 하나 | 수치 없음 |
| Borg | 자원 부족, 우선순위 | – | 옮기지 않고 죽인 뒤 다시 대기열로("rather than migrate or hibernate") | 짧은 CPU spike는 throttle로 견딘다 |
| GCE, Azure live migration | 유지보수, 고장(Azure는 "allocation optimizations"도 적음) | – | GCE 정지 중앙값 50 ms, p99 300 ms. Azure 대개 5초 이하 | 부하 burst 대응이라는 언급 없음 |
| Fly.io | host 과밀, drain | 정기 rebalance는 목표 | 멈추고 volume clone 후 재부팅 | 수치 없음 |
| E2B, Modal | 공개 기록 없음 | – | E2B pause GiB당 약 4초, resume 약 1초 | 실행 중 sandbox를 옮긴다는 기록 없음 |

## 우리 이야기에 주는 뜻(해석)

- **"업계가 쏠림을 막는다"만으로는 hand-off의 근거가 되지 않는다.** 업계가 막는 locality 쏠림 대부분은 배치 규칙으로 막히고, 대가는 locality를 잃는 것이다. 배치 세션의 sim에서도 locality 자체의 이득은 작았다(page cache 4~6%, 첫 읽기 2.3%).
- **근거가 되는 것은 배치 순간에 모르는 쏠림이다.** 명령·step 단계가 바뀌고, 메모리가 묶어 CPU가 부산물로 쏠리는 경우다. agent sandbox는 이 성질이 특히 강하다는 것을 이미 보였다(Terminal-Bench 메모리 예측 실패, test·build에 몰린 CPU).
- **업계 교정이 분 단위인 이유는 이동 비용이다.** 정지 10 ms 이동이 이 비용 가정을 바꾼다는 것이 주장할 점이다. 다만 비교 대상은 노드 안 throttle과 우선순위(Borg, DSec)다. 노드 전체 수요가 넘치는 때를 보여야 한다.
- **크기는 정직하게 적는다.** 192코어에서 잘 퍼뜨리면 0.01~2%, 지금 보이는 사용량으로 고르면 2.5~3.2%, 96코어 이하나 넓은 burst VM이면 1~10%다 [sim].

## 확인하지 못한 것
- PASch, Owl, FaaSched, Resource Central은 검색 요약만 봤다.
- Borg의 원인별 eviction 비율은 그림에만 있어 수치를 뽑지 못했다.
- descheduler, Koordinator, Tencent는 교정 효과의 정량 수치를 공개하지 않았다.

## 출처
- [Mitzenmacher, How Useful Is Old Information?](https://www.eecs.harvard.edu/~michaelm/postscripts/tpds2000.pdf)
- [Hermes, arXiv 2111.07226](https://arxiv.org/abs/2111.07226)
- [OpenWhisk ShardingContainerPoolBalancer @033793e](https://github.com/apache/openwhisk/blob/033793ea603e09ad5c5feaa29a4f9cb3cdcabaf2/core/controller/src/main/scala/org/apache/openwhisk/core/loadBalancer/ShardingContainerPoolBalancer.scala)
- [Qiu 외, FaaS for latency-critical services](https://par.nsf.gov/servlets/purl/10358766)
- [Tetris, SIGCOMM'14](https://www.cs.cmu.edu/~xia/resources/Documents/grandl_sigcomm14.pdf)
- [Borg, EuroSys'15](https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/43438.pdf)
- [Alibaba co-located workload 분석, arXiv 1808.02919](https://arxiv.org/abs/1808.02919)
- [Koordinator load-aware scheduling](https://koordinator.sh/docs/user-manuals/load-aware-scheduling), [load-aware descheduling](https://koordinator.sh/docs/user-manuals/load-aware-descheduling), [defaults.go @1e65d01](https://github.com/koordinator-sh/koordinator/blob/1e65d0173a39f3b8f9c062c5c60d4601f60cd53c/pkg/descheduler/apis/config/v1alpha2/defaults.go)
- [ACK load-aware scheduling](https://www.alibabacloud.com/help/en/ack/ack-managed-and-ack-dedicated/user-guide/use-load-aware-pod-scheduling), [ACK hotspot descheduling](https://www.alibabacloud.com/help/en/ack/ack-managed-and-ack-dedicated/user-guide/work-with-load-aware-hotspot-descheduling)
- [Tencent dynamic scheduler](https://www.tencentcloud.com/document/product/457/39119), [hotspot 정책](https://www.tencentcloud.com/document/product/457/67317), [TKE descheduler](https://www.tencentcloud.com/document/product/457/39146)
- [Kubernetes descheduler README @7609212](https://github.com/kubernetes-sigs/descheduler/blob/7609212587c1c1d0c1f71de979ff8fbfcd896bbb/README.md)
- [VMware DRS, VMTJ 2012](https://waldspurger.org/carl/papers/drs-vmtj-mar12.pdf), [DRS vSphere 7](https://www.vmware.com/docs/drs-vsphere7-perf)
- [OpenStack Watcher workload balance](https://docs.openstack.org/watcher/latest/strategies/workload_balance.html)
- [GCE live migration](https://docs.cloud.google.com/compute/docs/instances/live-migration-process), [Azure maintenance @2f92a16](https://learn.microsoft.com/en-us/azure/virtual-machines/maintenance-and-updates)
- [Fly.io machine migrations](https://fly.io/blog/machine-migrations/)
- [Brooker, Surprising Scalability of Multitenancy](https://brooker.co.za/blog/2023/03/23/economics.html)
- [Modal preemption](https://modal.com/docs/guide/preemption), [E2B persistence](https://docs.e2b.dev/sandbox/persistence)
