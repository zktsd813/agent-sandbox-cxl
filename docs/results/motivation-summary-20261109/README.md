# motivation 실험 정리 deck (2026-11-09)

`motivation-summary-20261109.pptx`는 CXL VM hand-off의 motivation 실험을 정리한 23장짜리 영어 deck이다. 실험을 새로 돌리지 않았다. 모든 숫자는 repo의 결과 파일이나 문서에서 왔고, 각 슬라이드 아래에 출처와 측정 조건을 적었다. 5장(16~18쪽)은 실측이 아니라 계산값이고, 6장(19~22쪽)은 설계 방향이다.

모양은 2026-10-28 산학과제 발표 deck을 따랐다. 4:3, 흰 배경, 굵은 제목과 주황 선, 번호 붙은 장 표지를 쓰고 글꼴은 모두 Calibri다. 내용 슬라이드는 bullet 두 줄과 그래프 하나다. 막대마다 색을 달리하고 검은 테두리를 둘렀다. 막대에 값을 직접 적고 값 축과 눈금선을 뺐다(GPU 그래프만 32 thread 축을 남겼다).

deck에서는 hand-off를 **cross-node context switch**라고 부른다(2026-11-09 사용자 요청). 아래 설명의 hand-off도 같은 것이다.

핵심 문장: 빠른 hand-off는 노드 불균형으로 생긴 대기를 대부분 없앤다. 하지만 그 대기는 느려짐의 작은 몫이라 명령 시간은 6% 안팎만 준다.

| 장 | 질문 → 답 | 근거 |
|---|---|---|
| 1 | CPU 경합은 생기는가? → 고르게 배치해도 한 노드만 넘친다 | 11-05 pool 이동 실측 4절(burst 시점), 2·6절(한 노드만 꽉 찼을 때 대기 50~71%) |
| 2 | hand-off가 그 대기를 없애는가? → 불균형 대기만, 빠를 때만 없앤다 | 11-05 5.2절. 사용률 83%의 CPU 대기(평균 대기 sandbox 수 5.45)를 합친 노드에도 남는 대기(3.78)와 불균형 대기(1.67)로 나눴다. 60 ms 이동은 전체 대기를 19%, 5초 이동은 3% 줄인다(불균형 대기 기준 61%, 10%). 합친 노드의 대기가 모든 정책에서 같다고 놓은 근사다 |
| 3 | 명령이 빨라지는가? → 6% 안팎. 두 노드를 합쳐도 느려짐 대부분이 남는다 | 11-05 5.2절. 느려짐을 단독 1.0 / 명령당 CPU 시간 증가(주로 clock) / 합쳐도 남는 대기 / 노드 불균형으로 나눴다(65·83·95%, 합친 노드의 CPU 시간 증가가 조금 더 커서 근사값). 60 ms 이동과 합친 노드 비교(41·65·83%) |
| 4 | 다른 기회가 있는가? → 없다 | CXL tax(10-14, cap sweep 8.5), microVM 시스템 자원(11-06), GPU 노드(A6000), sandbox 밖 CPU 작업(11-09) |
| 5 | 메모리가 밀도를 정하면? → image 단위로 모으고, 큰 덩어리(b=64)는 hand-off로 고친다 | **계산값**. 192코어 노드 16대, sandbox당 0.1코어(가정), fleet.py CPU 대기 곡선, bud05 clock. 'NUMA CPU contention 실험 준비' 세션이 계산해 보낸 표. 사용률 80% 조건은 일부러 뺐다 |
| 6 | 노드 사이에서 page cache를 공유할 수 있는가? → 오래된 값을 견디는 조회(Bloom filter + 재확인)를 쓰면 된다 | **설계 방향, 측정 없음**. 목표는 trace-character-20261109 3.5절(CXL의 접점은 image 공유, 노드 사이 page cache 중복 제거). 비일관 CXL에서는 다른 노드의 최신 쓰기가 안 보여 여러 노드가 고치는 정확한 metadata를 pool에 둘 수 없다(HANDOFF 2.3). 그래서 VM마다 writer가 하나인 Bloom filter를 CXL에 두고, hit은 정확한 index와 바이트 비교로 다시 확인한다(cxl-data-pooling.md). 오래된 bit는 공유 기회를 놓치거나 확인을 한 번 더 할 뿐 틀린 데이터를 주지 않는다. 지금 구현은 coherent QEMU에서만 돌렸다 |

"8+-core sandbox"는 100 ms 평균 CPU가 한 번이라도 8코어 이상인 sandbox다. 11-05 실험의 48개 trace 중 24개가 여기에 해당한다(cap sweep 8절).

| 파일 | 내용 |
|---|---|
| `build_data.py` | 결과 파일(JSON)에서 그래프 숫자를 모아 `chart-data.json`을 만든다. 문서 표에만 있는 값은 문서와 절을 `source`에 적어 옮겼다 |
| `chart-data.json` | 1~4장 그래프 데이터 |
| `image-placement-data.json` | 5장 숫자와 출처. 계산 스크립트는 repo에 없다. CPU 대기 곡선(virtual-node-rl-20261026 8절), image working set p50 0.136 GiB, peak 메모리 p50(node 0 0.63 GiB, 받은 값 0.65)만 다시 확인했다 |
| `build_deck.js` | pptxgenjs로 deck을 만든다. 그래프는 모두 PowerPoint native chart다 |

다시 만들기(저장소 최상위에서):

```bash
python3 docs/results/motivation-summary-20261109/build_data.py
NODE_PATH=<pptxgenjs@3.12.0가 있는 node_modules> APPLY_THEME=<pptx skill>/scripts/apply_theme.js \
  node docs/results/motivation-summary-20261109/build_deck.js
```

`build_deck.js`는 pptxgenjs 3.12가 여러 run으로 된 문단에 잘못 넣는 `<a:pPr>`를 지운다. 하나라도 남으면 저장을 멈춘다.

주의:
- 1~3장은 모두 11-05 실험(Docker, 같은 socket의 15코어 노드 2개, 컨테이너 수로 고르게 배치)이다. 부하는 경합이 생기도록 골랐다(빌드가 무거운 다언어 task, 빠른 LLM API, CPU 제한 없음). 이동은 cpuset만 바꾼 이상적인 hand-off라 CXL tax와 정지 시간이 없다.
- 두 노드가 같은 socket이라, 다른 서버로 옮겼을 때 clock 하락 몫이 줄어드는지는 재지 않았다.
- 4-1의 비교는 8+-core sandbox의 CXL tax 중앙값(+14%, trace 단위, 1회·고정 순서·schedutil)과 같은 trace의 60 ms 이동 이득(tool 시간 1.29 → 1.24, 사용률 41%)이다. 집계 방식이 달라 대략적인 비교다.
- 14쪽 오른쪽 그래프의 busy loop(엔진 core마다 pause loop 1~2개)는 실제 sandbox보다 무거운 부하다. C4의 실제 sandbox 명령을 같은 core에서 재생했을 때 vLLM sync 처리량은 4% 줄었다(README 5.5).
- GPU 노드 결과는 main에 없고 `origin/gpu-harvest-a6000-results` branch(commit c831300)의 `docs/results/gpu-harvest-a6000-20261109/`에 있다. `build_data.py`는 그 `g1/C4-analysis.json`에서 step 1·2 값을 옮겨 적었다.
