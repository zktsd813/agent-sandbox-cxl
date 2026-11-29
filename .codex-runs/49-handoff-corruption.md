# 49. 64-VM 두 host e2e에서 hand-off 뒤 guest 메모리가 깨지는 문제

너는 Codex다. 오늘 목표는 **64 VM, 두 host(bud05 = A, bud04 = B) e2e 정책 실행을 끝까지 성공시키는 것**이다. 먼저 `.codex-runs/47-PLAN.md`, `.codex-runs/48.report.md`, `.codex-runs/48b.report.md`, `.codex-runs/48-after-reboot.md`를 읽는다.

| 항목 | 값 |
|---|---|
| host | bud05 (지금 너는 bud05에서 돈다) |
| worktree | `/home/ijkim/agent-sandbox-cxl-wt/49` |
| branch | `codex49-handoff` (base `codex48-e2` f988115) |
| CPU | `0-7` 만. `nice -n 19 taskset -c 0-7 numactl --membind=0`. 24-31은 Claude의 실장비 실험이 쓴다 |
| 큰 파일 | `/Serverless/agent-sandbox-cxl/wt48/49/` |
| 증거 | `/Serverless/agent-sandbox-cxl/wt48/debug-handoff-20261129/` (읽기 가능 사본) |

제약: sudo 없음, module load 없음, `/dev/kvm`·`/dev/dax*`·`/dev/dsa*` 없음(TCG만), host sysfs 쓰기 없음, push 없음. NUMA 1(CPU 32-63)은 절대 쓰지 않는다.

## 지금까지 (Claude가 실장비에서 확인, 2026-11-29)

- 두 host 모두 커널 `6.6.0-rc6-roam-20261128`(Roam + Intel SVA flush-all 수정, upstream e7ad6c2a4b1a). 이 수정 뒤 한 host method1/method2 DSA가 fault 0으로 통과했다.
- 실행기 변경(f988115까지): `--policy least-active|static`, `--allow-diverged`, `--pool-overcommit`, `--meta-lanes`(VM당 80 MiB), DRAM 검사에 Inactive(file) 포함. guest init에 lo/hostname/hosts/pts/shm 추가(Maven surefire가 lo 없이 멈췄다).
- 4-VM SWE 두 host: PASS (hand-off 0회).
- 64 VM static (`main64.json`, host당 32 VM, E2_CPUS=24-31 = host당 8코어): **PASS**, 620 s, DSA COPY 15.2 GB, 오류 0, 모든 VM 콘솔에 oops 없음. 증거 `static/`.
- 64 VM least-active, DSA: **FAIL**. hand-off 53회(B→A 30, A→B 23, wall 중앙값 951 ms, 최대 2.57 s).
  - vm-17(caddy-5761)의 **두 번째** hand-off(B→A, gen 2, node 0 잔여 21,686쪽, chunks 57) 직후 guest가 panic.
  - `BUG: unable to handle page fault for address 0000000000860008`, `udp_lib_rehash+0xfe`, `__ip4_datagram_connect`, `Comm: go`. UDP hash slot(vmalloc `ffffc900009d3000`)에 쓰레기 포인터 0x860000. 즉 **guest kernel 데이터가 hand-off 뒤 잘못된 내용**이다.
  - 다른 63 VM 콘솔에는 oops 없음. hand-off가 없는 static 실행에는 없음.
  - 증거: `dsa-least/events.jsonl`, `dsa-least/vm-17-A/{serial.log,fc.log,packet}`, `dsa-least/agent-B/vm-17-B/{serial.log,fc.log}`, `dsa-least/pv-A.jsonl`, `dsa-least/agent-B/pv.jsonl`, `dsa-least/agent-*.stderr`.
- 별도 문제 1: vm-17이 죽은 뒤 **fleet 전체가 멈췄다**(180 s 이후 명령 완료 0, 725 s에 `missed E2_DONE 56`로 실패). 한 VM의 대기가 다른 VM의 dispatch를 막는 lock/구조가 있다.
- 별도 문제 2: hand-off wall에 검증 작업(디스크 sha256 `disk_check` 등)이 들어가 있어 정책 실험 비용을 부풀린다.
- Claude가 지금 같은 실행을 `--engine cpu`(DSA 없음)로 돌리고 있다. 결과는 `/Serverless/agent-sandbox-cxl/wt48/policy-20261128/runs6/`(chain.log, main64-least-cpu.log)에 생긴다. **분석 중간과 끝에 이 결과를 확인**해 DSA 경로인지 아닌지를 판정에 넣는다.

## 할 일

1. **원인 판정 (최우선).** 코드로 hand-off 전체 순서를 따라가며 guest 메모리가 틀릴 수 있는 지점을 모두 찾고, 각각 판정(맞음/틀림/불확실)과 근거(파일:줄)를 쓴다. 최소한 다음을 본다.
   - 방법 1의 node 0 잔여 이동: 출발 host가 잔여 page를 CXL home에 쓰고 write-back(clwb/flush)하는가, 도착 host가 그 home을 읽기 전에 invalidate하는가. 같은 home slot이 다른 VM·다른 host에서 재사용될 때 stale line이 남는가. **두 번째 hand-off**(같은 VM이 돌아올 때) 특유의 경로.
   - 도착 뒤 background promotion(home → DRAM)과 guest 실행이 겹칠 때 순서, EPT leaf 교체와 TLB/INVEPT.
   - e2pool sparse slot의 할당·반납·0 채우기(48에서 DSA scrub 추가: IRQ 완료와 local flush 뒤 free 목록 게시). 다른 host가 같은 slot을 쓰기 전 비일관 CXL에서 보이는 상태인지. pool overcommit(첫 touch 할당)에서 slot 부족 시 동작.
   - guest-driven demotion COPY(daemon, DSA/CPU)와 hand-off의 경계: unregister/drain이 끝나기 전에 export되는 COPY가 있는가. 48b의 fault 재시도(touch 후 재제출)가 다른 page를 덮을 수 있는가.
   - dirty ledger / write-back log가 hand-off 직전의 마지막 쓰기를 빠뜨리는가.
2. **고치기.** 원인을 고친다. 확신이 없으면 가장 유력한 후보 2개를 고치고, 다음 실장비 실행에서 구분할 수 있는 계측(예: hand-off 직전·직후 node 0 잔여 page와 home의 checksum 비교를 출발·도착에서 기록)을 넣는다. 계측은 실험 비용 측정과 섞이지 않게 켜고 끌 수 있게 한다.
3. **fleet 멈춤 고치기.** 한 VM이 죽거나 응답하지 않아도 다른 VM은 계속 진행하고, 실행은 해당 VM을 실패로 기록한 뒤 끝까지 간다(`--allow-diverged`처럼 선택 인자로 `--keep-going`). 최종 판정은 실패 VM을 명시한다.
4. **검증 비용 분리.** hand-off 경로의 디스크 sha256 같은 검증을 선택 인자로 끌 수 있게 하고(기본은 지금처럼 켬), 정책 실험에서는 끄고 돌릴 수 있게 한다. 끈 상태에서도 정확성 신호(guest 커널 oops 검사, 명령 rc, 최종 disk check)는 유지한다.
5. **시험.** TCG와 단위 시험으로 가능한 범위를 확인한다. 두 host·비일관 CXL은 흉내 낼 수 있으면 흉내 낸다(같은 host에서 A/B 역할).
6. **Claude 실행 명령.** 실장비에서 원인을 확정하는 짧은 실행(예: 64 VM 대신 16 VM + 강제 반복 hand-off)과, 그다음 64 VM static/least-active e2e 명령을 적는다. 기존 실행 스크립트 형식은 `/Serverless/agent-sandbox-cxl/wt48/policy-20261128/runs5/chain.sh`를 따른다. bundle 재빌드 명령도 적는다(`.codex-runs/48/build-bundle.sh`, peer bundle `/Serverless/agent-sandbox-cxl/metal48/bundle`).

## 결과물

- `codex49-handoff`에 local commit. push 안 함.
- `.codex-runs/49.report.md`: 맨 위 5–10줄에 원인 판정과 고친 것, CPU 실행 결과를 반영한 판정. 그 아래 Claude 실행 명령.
- 빠르게. 2시간 안에 1차 보고를 목표로 한다.
