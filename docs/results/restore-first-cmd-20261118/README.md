# snapshot 복원 뒤 명령 시간 (2026-11-18)

sandbox를 snapshot으로 내렸다가 복원하면, 복원 호출은 금방 끝나지만 guest 메모리는 쓸 때 하나씩 들어온다. 그래서 복원 뒤 첫 명령이 느려진다. 공개 자료는 복원 호출 시간만 보고하고 그 뒤 명령 시간은 거의 보고하지 않는다. 여기서는 실제 Firecracker microVM에서 agent 명령을 돌리다가 snapshot을 뜨고, 복원한 VM과 내리지 않은 VM에서 같은 명령의 시간을 비교했다.

도구는 `experiments/contention/restore_cmd.py`(측정)와 `restore_report.py`(집계)다. trace별 원값은 [raw/](raw/), 명령 하나당 한 줄로 정리한 값은 [rows.json](rows.json)과 [per-command.md](per-command.md), 집계 출력은 [summary.txt](summary.txt)에 있다. 8절의 추가 측정은 [raw-holes/](raw-holes/)와 [holes-compare.json](holes-compare.json)에, 7절의 메모리 구성은 [raw-mem/](raw-mem/)에 있다.

## 결론

1. **복원 호출은 18 ms다.** 프로세스 시작 4 ms, snapshot 적재 14 ms다. snapshot 파일이 host page cache에 있든 없든 같다. 처음부터 부팅하면 0.25초다.
2. **snapshot 파일이 page cache에 있으면 복원 뒤 느려짐이 작다.** 첫 명령이 중앙값 7 ms 늘고, 0.1초 넘는 명령은 6~8% 는다. 둘째 명령부터는 거의 그대로다. 다만 이 조건은 메모리를 아끼지 못한다. page cache가 파일 2 GiB를 잡고, 복원한 VM이 고쳐 쓴 page를 따로 더 잡는다(7절). 이 값은 미리 읽기가 닿을 수 있는 아래쪽 한계로 읽어야 한다.
3. **page cache에 없으면 복원 뒤 첫 무거운 명령이 크게 느려진다.** 0.1~1초짜리 명령이 중앙값 +233 ms(×1.47), 1~10초짜리가 +668 ms(×1.35)다. 가장 큰 경우는 1.3초짜리 Rust build가 +1.5초(×2.2)다. 쓰던 page를 다시 읽는 데 1 MiB당 약 2.2 ms가 든다.
4. **가벼운 명령은 절대값이 작아도 배수로는 크다.** 3 ms짜리 명령이 cache에 없을 때 +26 ms(×8)다. 명령 넷을 묶어 보면 +44~306 ms(중앙값)다.
5. **부팅 직후 뜬 snapshot(general VM)은 손해가 거의 없다.** 첫 명령 +7 ms(cache에 있음), +36 ms(없음)이고, 복원한 VM이 잡는 메모리는 부팅한 VM의 44%다.
6. **느려짐은 쓰던 page를 다시 읽는 데서 온다.** Firecracker는 안 쓴 메모리도 0으로 채워 파일에 쓰고, 복원한 guest가 새 메모리를 잡으면 그 0을 disk에서 읽는다. 이 부분을 파일의 구멍으로 바꾸면 읽는 양은 절반이 되지만 시간은 10%만 준다(8절).
7. **network를 쓰는 명령은 복원 뒤에도 그대로 돈다.** 명령 238개 모두 return code가 기준과 같았다. 다만 내려받기 시간이 실행마다 초 단위로 흔들려서 복원의 영향을 가릴 수 없었다.

## 조건

| 항목 | 값 |
|---|---|
| host | bud05, NUMA 0. microVM은 CPU 24-27, 측정 script는 30-31. 같은 시각에 CPU 0-23에서 다른 실험(중첩 VM 2개)이 돌고 있었다 |
| microVM | Firecracker v1.17.0, guest kernel 6.1.188, 1 vCPU, 2 GiB, TAP 하나(NAT로 외부 접속), 한 번에 하나만 실행 |
| 저장 장치 | snapshot과 disk는 NVMe(Samsung 990 PRO)의 ext4. read-ahead 128 KB(기본값) |
| snapshot | Firecracker full snapshot. guest 메모리 전체(2 GiB)를 파일로 쓴다. 복원은 그 파일을 private으로 mmap한다(Firecracker 기본) |
| huge page | 쓰지 않는다(THP `madvise`, Firecracker는 요청하지 않음). 기준과 복원 모두 4 KB page다 |
| base image | 모든 조건에서 host page cache에 올려 둔다 |
| 기준 | 내리지 않은 VM의 명령 시간. 같은 재생을 두 번 돌려 평균한다(두 번의 차이 중앙값 2.7%, 50 ms 이하 명령은 0.2 ms) |
| 반복 | 조건마다 3회(채점 trace는 2회), 순서는 섞는다. 표의 값은 중앙값 |
| 명령 시간 | guest가 serial에 찍는 시작·끝 표시 사이를 host 시계로 잰다 |

**재는 순서.** VM을 부팅해 기록된 명령을 차례로 돌린다. 정해 둔 명령 직전에 guest가 1초 쉬고, 그때 host가 VM을 멈춰 snapshot을 뜨고 쓰기 disk 두 개를 복사한 뒤 다시 돌린다. 이 VM은 끝까지 살아서 기준이 된다. 그다음 snapshot마다 새 Firecracker 프로세스에서 복원해 그 명령과 뒤 3개를 잰다.

**두 복원 조건.**

| 이름 | snapshot의 메모리 파일 |
|---|---|
| cache에 있음 | 복원 전에 파일 전체를 읽어 host page cache에 올린다. 같은 서버에서 방금 내린 sandbox를 다시 올리는 경우다 |
| cache에 없음 | 그 파일만 page cache에서 내린다(`POSIX_FADV_DONTNEED`). 메모리를 실제로 비운 뒤 다시 올리는 경우다 |

**snapshot을 뜨는 지점.** trace마다 최대 세 곳이다.

| 지점 | 뜻 | 개수 |
|---|---|---|
| 부팅 직후 | 아무 명령도 돌리기 전. general VM의 snapshot에 해당한다 | 26 |
| 무거운 명령 앞 | 같은 종류의 무거운 명령(test, build, run, install)을 이미 한 번 돌린 뒤 | 26 |
| 가벼운 명령 앞 | 무거운 명령 뒤에 오는 탐색·git·수정 명령 앞 | 16 |

**workload 26개.**

| 묶음 | trace | 내용 |
|---|---|---|
| 다언어 SWE | 12 | Go(gin, caddy), Rust(tokio, bat), Java(gson, lombok), C(redis, jq), C++(nlohmann/json), Ruby(rubocop), PHP(laravel), JavaScript(preact) |
| Python RL rollout | 4 | fdbk, wtforms, pyatv, streamlink. agent가 탐색·수정·실행·test를 섞어 돌린 기록 |
| Python 채점 | 10 | patch 적용, 설치, test suite 실행. networkx, pennylane, zarr, mlxtend, vyper, werkzeug, cfn-lint, tensorflow-onnx, cf-python, mashumaro |

명령은 모두 238개다. 그중 network를 쓴 18개(대부분 `pip install`)는 2~5절의 집계에서 빼고 6절에서 따로 본다.

## 1. 복원 호출과 snapshot 뜨기

| 항목 | 값 |
|---|---|
| 처음부터 부팅 (Firecracker 시작 → guest 준비) | 0.25초 |
| 복원: 프로세스 시작 → API 준비 | 4.4 ms |
| 복원: snapshot 적재 → 재개 (cache에 있음) | 13.6 ms (p90 19.6) |
| 복원: snapshot 적재 → 재개 (cache에 없음) | 13.8 ms (p90 18.7) |
| snapshot 뜨기 (VM을 멈춘 채) | 1.25초 (최대 2.93초) |
| vCPU·장치 상태 파일 | 15 KiB |
| 메모리 파일 | 2.0 GiB (guest 메모리 전체, 빈 page 포함) |

- **복원 호출은 메모리 크기와 무관하다.** 파일을 mmap만 하고 내용은 읽지 않는다.
- **뜨는 쪽이 비싸다.** 실제로 쓰인 메모리가 82 MiB든 1.3 GiB든 2 GiB를 다 쓴다. 바뀐 page만 쓰는 방식(diff snapshot)은 재지 않았다.

## 2. 복원 뒤 명령이 얼마나 늘어나나

network를 쓰지 않은 명령만 셌다. "추가"는 복원한 VM의 시간에서 기준을 뺀 값이다.

| 지점 | 순서 | 명령 수 | 기준 (중앙값) | cache에 있음: 추가 (중앙값, p90) | cache에 없음: 추가 (중앙값, p90) |
|---|---|---|---|---|---|
| 부팅 직후 | 첫 명령 | 26 | 17 ms | +7 ms, +9 ms | +36 ms, +46 ms |
| 부팅 직후 | 둘째 | 17 | 3 ms | 0, +1 ms | +1 ms, +4 ms |
| 부팅 직후 | 셋째·넷째 | 42 | 4 ms | 0, +3 ms | +1 ms, +49 ms |
| 무거운 명령 앞 | 첫 명령 | 19 | 302 ms | +20 ms, +146 ms | +196 ms, +924 ms |
| 무거운 명령 앞 | 둘째 | 22 | 29 ms | +1 ms, +37 ms | +3 ms, +69 ms |
| 무거운 명령 앞 | 셋째·넷째 | 31 | 17 ms | 0, +6 ms | +1 ms, +45 ms |
| 가벼운 명령 앞 | 첫 명령 | 16 | 3 ms | +2 ms, +13 ms | +26 ms, +125 ms |
| 가벼운 명령 앞 | 둘째 | 15 | 4 ms | +1 ms, +10 ms | +3 ms, +207 ms |
| 가벼운 명령 앞 | 셋째·넷째 | 32 | 5 ms | 0, +40 ms | +2 ms, +94 ms |

명령 넷을 한 묶음으로 더하면 다음과 같다.

| 지점 | 묶음 수 | 기준 (중앙값) | cache에 있음: 추가 (중앙값, p90) | cache에 없음: 추가 (중앙값, p90, 최대) |
|---|---|---|---|---|
| 부팅 직후 | 17 | 0.05초 | +8 ms, +34 ms | +44 ms, +151 ms, +434 ms |
| 무거운 명령 앞 | 18 | 0.83초 | +49 ms, +140 ms | +306 ms, +923 ms, +1,588 ms |
| 가벼운 명령 앞 | 15 | 0.11초 | +13 ms, +162 ms | +135 ms, +396 ms, +820 ms |

- **첫 명령이 대부분을 낸다.** shell, 실행 파일, library처럼 모든 명령이 쓰는 page가 첫 명령에서 들어온다.
- **뒤 명령도 새 종류면 다시 낸다.** 가벼운 명령 뒤에 build나 test가 오면 그 명령이 자기 page를 가져온다(둘째 명령의 p90 +207 ms가 이 경우다).

## 3. 명령 길이와 종류별

복원 뒤 첫 명령을 기준 시간으로 나눴다.

| 기준 시간 | 명령 수 | cache에 있음: 추가, 배수 | cache에 없음: 추가, 배수 |
|---|---|---|---|
| 10 ms 미만 | 15 | +2 ms, ×1.68 | +18 ms, ×8.2 |
| 10~100 ms | 34 | +7 ms, ×1.37 | +38 ms, ×3.2 |
| 0.1~1초 | 8 | +47 ms, ×1.08 | +233 ms, ×1.47 |
| 1~10초 | 3 | +113 ms, ×1.06 | +668 ms, ×1.35 |
| 10초 이상 | 1 | −51 ms, ×1.00 | +457 ms, ×1.04 |

종류별 첫 명령이다.

| 종류 | 명령 수 | 기준 (중앙값) | cache에 있음: 추가, 배수 | cache에 없음: 추가, 배수 |
|---|---|---|---|---|
| test | 9 | 0.79초 | +73 ms, ×1.10 | +457 ms, ×1.53 |
| build | 4 | 0.56초 | +28 ms, ×1.14 | +210 ms, ×1.89 |
| run (script 실행) | 9 | 18 ms | +6 ms, ×1.31 | +36 ms, ×3.2 |
| 수정 | 10 | 17 ms | +6 ms, ×1.38 | +37 ms, ×3.2 |
| git | 8 | 7 ms | +6 ms, ×1.72 | +68 ms, ×9.2 |
| 탐색 (cat, grep, ls) | 21 | 13 ms | +5 ms, ×1.46 | +34 ms, ×3.7 |

- **추가 시간은 명령이 쓰는 메모리 양을 따른다.** 그래서 긴 명령일수록 절대값은 크고 배수는 작다.
- **복원 뒤 첫 무거운 명령의 합계.** 19개를 더하면 기준 22.0초, cache에 있음 22.8초(+4%), cache에 없음 28.0초(+27%)다.

## 4. 무거운 명령 하나씩

snapshot 직전에 같은 종류를 이미 한 번 돌린 명령이다. "쓰인 메모리"는 snapshot 시점에 VM이 잡고 있던 양이다.

| workload | 언어 | 종류 | 기준 | cache에 있음 | cache에 없음 | 쓰인 메모리 | 없음 조건에서 읽은 양 |
|---|---|---|---|---|---|---|---|
| gin | Go | build | 0.049초 | 0.070 | 0.244 | 530 MiB | 86 MiB |
| nlohmann/json | C++ | test | 0.067초 | 0.075 | 0.128 | 111 MiB | 33 MiB |
| jq | C | build | 0.302초 | 0.338 | 0.482 | 189 MiB | 84 MiB |
| werkzeug | Python | test | 0.615초 | 0.702 | 1.108 | 366 MiB | 212 MiB |
| networkx | Python | test | 0.695초 | 0.768 | 1.062 | 245 MiB | 155 MiB |
| caddy | Go | test | 0.787초 | 0.933 | 1.711 | 544 MiB | 484 MiB |
| redis | C | build | 0.820초 | 0.840 | 1.044 | 229 MiB | 178 MiB |
| rubocop | Ruby | test | 0.947초 | 1.006 | 1.188 | 212 MiB | 124 MiB |
| bat | Rust | build | 1.300초 | 1.511 | 2.842 | 962 MiB | 1,038 MiB |
| mlxtend | Python | test | 1.309초 | 1.385 | 1.771 | 239 MiB | 295 MiB |
| tokio | Rust | test | 2.217초 | 2.330 | 2.886 | 657 MiB | 847 MiB |
| preact | JavaScript | test | 3.607초 | 3.948 | 5.241 | 944 MiB | 857 MiB |
| tensorflow-onnx | Python | test | 12.763초 | 12.712 | 13.220 | 86 MiB | 964 MiB |

- **Rust와 JavaScript가 가장 크다.** build 산출물과 `node_modules`가 guest의 파일 cache에 수백 MiB 올라가 있고, 다음 명령이 그것을 다시 읽는다.
- **Java 둘(gson, lombok)과 PHP는 이 표에 없다.** 고른 지점의 명령이 2~3 ms짜리였다(+1 ms, +16 ms).
- **preact는 network를 0.7 MiB 썼지만 반복 사이 차이가 작아서(3.93~4.04초) 넣었다.**

## 5. 느려짐이 어디서 오나

| 항목 | 값 |
|---|---|
| cache에 있음: 추가 page fault 하나당 | 4.3 µs (첫 명령 합계: fault 25만 개, 1.08초) |
| cache에 없음: 읽은 1 MiB당 | 1.47 ms (첫 명령 합계: 5.5 GiB, 8.0초) |
| cache에 없음: disk를 읽은 fault 하나당 읽은 양 | 570 KiB |
| 첫 무거운 명령 19개의 VMM CPU 합계 | 기준 22.4초, 있음 23.2초, 없음 25.0초 |
| 같은 명령의 실제 시간 합계 | 기준 22.0초, 있음 22.8초, 없음 28.0초 |

- **cache에 있으면 비용은 fault 처리뿐이다.** page는 이미 메모리에 있고 guest 주소에 연결만 한다. 추가 시간이 거의 다 CPU 시간이다.
- **cache에 없으면 절반은 disk를 기다린다.** 늘어난 6.0초 중 CPU는 2.6초다.
- **한 번도 안 쓴 메모리도 disk에서 읽는다.** Firecracker는 빈 page도 0으로 채워 파일에 쓴다. 복원한 guest가 새 메모리를 잡으면 그 0을 disk에서 읽어 온다. tensorflow-onnx는 snapshot 때 86 MiB만 쓰고 있었는데 test가 964 MiB를 읽었다. 부팅한 VM이었다면 읽을 것이 없는 메모리다. 그래서 위의 1.47 ms는 빈 page와 쓰던 page가 섞인 평균이다. 8절에서 둘을 나눴다.

## 6. network를 쓰는 명령

| 항목 | 값 |
|---|---|
| network를 쓴 명령 | 18개 (`pip install` 14, test 4) |
| return code가 기준과 다른 명령 | 238개 중 0개 |
| 같은 조건 안에서 반복 사이 차이 | 초 단위 (예: mashumaro 설치 2.9~18.2초, pennylane 설치 35~47초) |

- **복원한 VM은 같은 TAP과 주소를 다시 써서 바로 통신한다.** 설치 명령이 복원 뒤에도 성공했다.
- **복원의 영향은 내려받기 시간의 흔들림에 묻힌다.** 기준 두 번 사이에도 0.2~3.7초가 다르다.
- **멈출 때 열려 있던 연결은 없었다.** 명령이 끝난 뒤에 snapshot을 떴기 때문이다. 실행 중인 연결이 끊기는 경우는 재지 않았다.

## 7. 복원한 VM이 잡는 메모리

복원한 VM이 잡은 메모리를 snapshot 때 쓰이던 메모리로 나눈 비율이다(trace별 비율의 중앙값).

| 지점 | snapshot 때 쓰인 메모리 (중앙값, 범위) | 첫 명령이 끝났을 때 | 넷째 명령이 끝났을 때 |
|---|---|---|---|
| 부팅 직후 | 82 MiB (82~83) | 44% | 49% |
| 무거운 명령 앞 | 111 MiB (84~962) | 78% | 80% |
| 가벼운 명령 앞 | 232 MiB (114~1,271) | 20% | 32% |

- **복원한 VM은 쓴 page만 다시 잡는다.** 가벼운 명령만 이어지면 원래의 20~32%로 돈다.
- 무거운 명령 앞의 78%에는 그 명령이 새로 잡은 메모리가 섞여 있다.

**host가 실제로 쓰는 DRAM.** 위 비율은 VM 프로세스만 본 값이다. snapshot 파일이 page cache에 차지하는 양을 더해야 내리지 않은 VM과 비교할 수 있다. 8개 trace(gin, caddy, bat, preact, wtforms, fdbk, werkzeug, networkx)를 조건마다 1회씩 다시 돌려, 복원 뒤 명령 넷이 끝났을 때를 쟀다(MiB, 중앙값).

| 지점 | 내리지 않은 VM | cache에 있음: page cache의 파일 + VM이 따로 잡은 양 | cache에 없음: 읽혀 들어온 파일 + VM이 따로 잡은 양 |
|---|---|---|---|
| 부팅 직후 (8) | 82 | 2,048 + 23 | 49 + 23 |
| 무거운 명령 앞 (8) | 447 | 2,048 + 89 | 336 + 93 |
| 가벼운 명령 앞 (6) | 538 | 2,048 + 42 | 246 + 44 |

- **"cache에 있음"은 내리지 않은 VM보다 DRAM을 더 쓴다.** 파일 전체(빈 page 포함 2 GiB)가 page cache에 있고, VM이 고쳐 쓴 page는 복사본이 하나 더 생긴다. 빈 부분을 빼고 세어도 쓰이던 메모리의 0.93배가 cache에 있어야 하므로 줄어드는 것이 없다.
- **그래서 이 조건은 sandbox 하나를 내렸다 올리는 방법으로는 의미가 없다.** 남는 차이는 page cache가 swap 없이도 회수된다는 것뿐이고, 그것은 내리지 않은 VM에 swap을 붙여도 얻는다.
- **의미가 있는 경우는 snapshot 하나를 여러 VM이 쓸 때다.** 부팅 직후 snapshot에서는 VM마다 따로 잡는 양이 23 MiB이고(부팅한 VM은 82 MiB), 파일은 한 벌만 cache에 있으면 된다. 여러 VM을 동시에 띄워 공유를 직접 재지는 않았다.
- **"cache에 없음"도 복원한 뒤에는 DRAM이 돌아온다.** 무거운 명령 뒤에는 읽혀 들어온 파일과 VM의 복사본을 더해 내리지 않은 VM의 1.39배다(trace별 비율의 중앙값). 고쳐 쓴 page가 두 벌이 되고, 미리 읽기가 안 쓰는 page도 가져오기 때문이다. 읽혀 들어온 파일 쪽은 압박이 오면 회수된다. DRAM이 비는 것은 내려가 있는 동안이다.

## 8. 빈 page를 구멍으로 바꾼 snapshot

snapshot을 뜬 뒤 메모리 파일에서 0뿐인 block을 구멍으로 바꿨다(`fallocate --dig-holes`). 구멍은 disk를 읽지 않고 0으로 채워진다. 무거운 명령이 있는 13개 trace를 "cache에 없음" 조건으로 2회씩 다시 쟀다. 기준과 "전체 파일" 값은 앞의 측정이다.

| 항목 | 기준 | 전체 파일 | 구멍으로 바꿈 |
|---|---|---|---|
| 복원 뒤 첫 무거운 명령 12개의 합계 | 21.9초 | 27.7초 (+5.8) | 27.1초 (+5.2) |
| 그 명령들이 disk에서 읽은 양 | – | 4,500 MiB | 2,355 MiB |
| 명령 넷 묶음 전체(119개)의 합계 | 76.6초 | 86.5초 (+9.8) | 85.5초 (+8.9) |
| 묶음 전체가 읽은 양 | – | 7,974 MiB | 3,826 MiB |

| workload | 읽은 양: 전체 → 구멍 | 명령 시간: 전체 → 구멍 (기준) |
|---|---|---|
| tensorflow-onnx test | 964 → 34 MiB | 13.22 → 12.96초 (12.76) |
| tokio test | 847 → 277 MiB | 2.89 → 2.78초 (2.22) |
| bat build | 1,038 → 718 MiB | 2.84 → 2.76초 (1.30) |
| mlxtend test | 295 → 151 MiB | 1.77 → 1.72초 (1.31) |
| redis build | 178 → 83 MiB | 1.04 → 1.04초 (0.82) |
| caddy test | 484 → 428 MiB | 1.71 → 1.62초 (0.79) |

- **읽는 양은 절반이 되지만 시간은 10%만 준다.** 줄어든 0.6초는 기준을 다시 잰 차이(0.3초)의 두 배 정도라서, 효과가 작다는 것까지만 말할 수 있다.
- **빈 page는 싸게 읽힌다.** 0.1초 넘는 첫 명령 10개에서 빈 page 2,133 MiB에 0.57초(1 MiB당 0.27 ms), 쓰던 page 2,249 MiB에 5.0초(1 MiB당 2.2 ms)다. 새로 잡는 메모리는 주소 순서대로 쓰여서 미리 읽기가 맞고, 쓰던 page는 흩어져 있어서다. 접근 순서를 직접 보지는 않았으므로 이유는 추정이다.
- **파일은 작아진다.** 구멍을 뺀 실제 내용은 snapshot 때 쓰이던 메모리의 0.93배다. 부팅 직후 69 MiB, 가장 큰 경우 1.24 GiB다(전체 파일은 항상 2 GiB).
- **느려짐을 줄이려면 쓰던 page를 미리 읽어야 한다.** 구멍만으로는 안 된다.

## 뜻

- **시작용 snapshot은 충분하다.** 부팅 직후 snapshot은 복원 18 ms에 첫 명령 +7 ms다. general VM을 미리 띄워 둘 이유가 시간 쪽에는 없고, 메모리는 복원 쪽이 적다.
- **일하던 sandbox를 내렸다 올리는 쪽은 선택이 갈린다.**
  - snapshot을 page cache에 둔 채면 느려짐은 몇 %지만 DRAM을 내리지 않은 VM보다 더 쓴다(7절). 고를 이유가 없는 선택지다.
  - disk로 내리면 DRAM은 비지만 다음 무거운 명령이 0.2~1.5초 늦는다. sandbox 명령의 중앙값이 수십 ms라서 가벼운 명령도 배수로는 3~8배다.
- **이것이 CXL에 두는 방식과 겨루는 값이다.** 두 방식을 같은 명령으로 나란히 잰 것은 아니고, 아래는 따로 잰 값을 맞춰 본 것이다.
  - CXL에 둔 채 돌리면 복원 단계가 없지만 무거운 명령이 도는 내내 느리다(11-12 측정에서 test·build +31~86%). disk 복원은 한 번만 내고 그 뒤는 DRAM 속도다. 1초짜리 명령에서는 둘이 비슷한 크기이고, 명령이 길수록 disk 복원이 유리하다.
  - 무거운 명령이 시작할 때 CXL에서 DRAM으로 올리면, 옮기는 속도가 값을 정한다. 이 DCD의 읽기 대역폭 10.3 GB/s로 통째로 복사한다면 1 MiB당 약 0.1 ms다(추정, VM 메모리로 재지 않음). 여기서 잰 disk 복원은 쓰던 page 1 MiB당 약 2.2 ms다.
- **snapshot을 뜨는 1.25초는 따로 든다.** LLM 대기의 절반은 2초보다 짧다. 대기마다 뜨면 다음 명령이 snapshot이 끝나기를 기다리는 경우가 생긴다.

## 측정이 다루지 않은 것

- **여러 VM을 한꺼번에 복원할 때.** 하나씩만 쟀다. cache에 없는 조건은 disk를 나눠 쓰면 더 느려진다.
- **snapshot이 다른 서버나 원격 저장소에 있을 때.** 로컬 NVMe만 쟀다.
- **미리 읽기.** 쓰일 page를 기록해 두었다가 먼저 읽는 방식(REAP)과 userfaultfd 복원은 재지 않았다.
- **큰 sandbox.** guest 2 GiB, 쓰인 메모리 최대 1.3 GiB까지다.
- **vCPU 여러 개.** 1 vCPU만 쟀다.
- **명령이 도는 중에 내리는 경우와 열린 TCP 연결.**
- **SWE 밖의 agent.** browser, desktop, 데이터 분석 agent는 없다.
- **무거운 명령의 수.** 0.1초 넘는 첫 명령은 12개뿐이다.

## 다시 돌리는 방법

```bash
cd experiments/contention
python3 restore_cmd.py --network --candidates candidates-rl.json --out .local/restore-cmd/run2 \
    --entries kangasta__fdbk-77_14652 wtforms__wtforms-823_12496 postlund__pyatv-2077_15344 streamlink__streamlink-3421_14658
python3 restore_cmd.py --network --candidates candidates-all.json --out .local/restore-cmd/run2 \
    --entries gin-gonic__gin-1805 redis__redis-10095 rubocop__rubocop-13479 laravel__framework-53949 nlohmann__json-4237 \
    caddyserver__caddy-5404 jqlang__jq-2919 tokio-rs__tokio-6724 preactjs__preact-3562 google__gson-1100 \
    projectlombok__lombok-3602 sharkdp__bat-562
python3 restore_cmd.py --network --reps 2 --candidates .local/reward-eval/candidates.json --out .local/restore-cmd/run2 \
    --entries Fatal1ty__mashumaro-116_14600-eval NCAS-CMS__cf-python-551_13360-eval networkx__networkx-3072_14384-eval \
    pennylaneai__pennylane-3369_13472-eval zarr-developers__zarr-python-2755_13560-eval rasbt__mlxtend-765_14344-eval \
    vyperlang__vyper-2627_15848-eval pallets__werkzeug-2402_13624-eval aws-cloudformation__cfn-lint-3684_13368-eval \
    onnx_tensorflow-onnx_pr984_13336-eval
python3 restore_cmd.py --network --dig-holes --conditions cold --reps 2 ...   # 8절: 같은 trace 13개, --out run3-holes
python3 restore_cmd.py --report .local/restore-cmd/run2    # 명령별 표
python3 restore_report.py .local/restore-cmd/run2          # 집계
```

- `--network`는 `sudo`로 TAP `rct0`를 만들어 bridge `ctbr0`에 붙이고 끝나면 지운다. bridge와 NAT 규칙은 `sandbox.py`가 쓰는 것을 그대로 쓰고 남겨 둔다.
- 다언어 12개는 microVM disk가 필요하다. `sandbox.build_image(entry, True)`로 Docker image에서 만들었고 `.local/images`에서 실제로 약 14 GB를 쓴다(disk 크기 합은 46 GiB).
- 작업 파일은 `.local/restore-cmd/work`에 생기고 trace가 끝나면 지워진다.
