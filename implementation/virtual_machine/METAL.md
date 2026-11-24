# bud05 ↔ bud04: 빠른 실험 hand-off runbook (26)

26번은 빌드·파일/memfd 시험·비root preflight·bundle 복사까지 준비한다.
아래 module 적재, root 검사, DAX mmap, 실제 suite는 Claude 검토 후 사용자 승인 범위에서 실행한다.
Codex는 로컬·원격 모두 sudo, module/sysfs 변경, DAX open을 하지 않는다.

두 host에서 같은 CXL byte의 HPA가 같아야 한다. 주소 보정은 없다.
Region0, dax32, 다른 세션의 VM·프로세스·파일을 건드리지 않는다. NFS와 중첩 lab은 쓰지 않는다.
모든 명령은 NUMA0에서 실행한다. 빌드는 nice19·공유 quiet.lock·최대16 jobs다.

## 산출물과 배치

- bud05: `implementation/virtual_machine/.local/metal/20261124-fast/`
- bud04: `/home/ijkim/agent-sandbox-cxl-metal/fast-20261124/{code,bundle,runs}/`
- 모듈: 각 bundle의 `modules/{kvm.ko,kvm-intel.ko}`. mapper 모듈과 `/dev/cxl_pool`은 없다.
- 소스 보존: annotated tag `vm-pre-mapper-removal-20261123` (37ae490), push하지 않음.
- hash: bundle `SHA256SUMS`, module 감사: bud05 `host-final/build-evidence.json`.

| 내용 | 장치 | 장치 안 offset | 크기 | HPA |
|---|---|---:|---:|---:|
| guest RAM | dax62.0 | 0 | 2 GiB | `0x4780000000` |
| EPT 표 | dax63.0 | 0 | 16 MiB | `0x4800000000` |
| metadata (owner/log/mailbox) | dax63.0 | 16 MiB | 64 MiB | `0x4801000000` |

RAM은 고정 HVA `0x400000000000`에서 직접 MAP_SHARED한다.
RAM이 두 장치에 걸치면 예약한 HVA에 MAP_FIXED로 이어 붙인다. memslot은 하나다.
GPA page i의 집은 RAM 시작 offset + i×4096이며 위치 표가 없다.
EPT와 metadata는 각각 한 장치 안에 있어야 한다. EPT HPA는16 MiB 정렬,
장치는 device_dax·align4096·단일 dev_pagemap·vmemmap_shift0이어야 한다.

bud05의 운영자 root shell에서 다음 변수를 설정한다.

```bash
cd /home/ijkim/agent-sandbox-cxl-latest
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-fast
R=/home/ijkim/agent-sandbox-cxl-metal/fast-20261124
N=(numactl --cpunodebind=0 --membind=0)
P=(--devices dax62.0 dax63.0 --ram-device dax62.0 --ram-offset 0
   --memory-mib 2048 --ept-device dax63.0 --ept-offset 0
   --metadata-device dax63.0 --metadata-offset 16777216)
# 기존 ijkim SSH key로 연결하고 원격 실행만 운영자의 승인된 root 권한 사용.
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n'
   --remote-root "$R")
"${N[@]}" python3 "$V/metal.py" plan "${P[@]}"
```

비root 준비 점검은 `--ssh-command ssh --remote-exec-prefix ''`로 실행한다.
`inspect/preflight`는 proc/sysfs·일반 파일만 읽고 DAX/KVM을 열지 않는다.
커널·microcode·cmdline(root UUID 제외)·SMT·CPU core·자산 hash가 같아야 한다.
node0 free는 host별 예산8GiB + 여유4GiB 이상이어야 한다. controller0–1, vCPU2–3을 쓴다.
2026-11-23 현장 인계 상태는 양쪽 stock KVM, SMT on, dax62/63 device_dax·align4096이다.
SMT나 장치 상태를 자동 변경하지 않는다. 불일치하면 운영자가 원인을 확인한다.

## root 읽기 전용 검사와 module 교체

각 host에서 다른 VM이 0인지, KVM refcount/holders가 예상 값인지 먼저 확인한다.
다른 세션을 종료하지 않는다. 강제 unload, depmod, module 설치, 재부팅은 하지 않는다.

```bash
"${N[@]}" lsmod
"${N[@]}" sh -c 'cat /sys/module/kvm_intel/refcnt; ls /sys/module/kvm/holders'
"${N[@]}" fuser -v /dev/dax62.0 /dev/dax63.0
# 열린 fd가 없을 때 fuser rc=1. 오류와 permission failure도 중단 사유다.
# 목적: CFMWS/resource/iomem에 같은 HPA와 System RAM 비중첩을 확인.
"${N[@]}" python3 "$V/metal.py" root-check "${P[@]}" --output "$M/root-A.json"
# bud04 root에서는 V=$R/code, output=$R/root-B.json로 같은 명령.
```

읽기 검사에는 되돌리기가 없다. root-check의 failures가 비어야 한다.
장치 mode/align이 이미 맞으므로 DCD handler reprobe나 daxctl 변환은 하지 않는다.
틀리면 여기서 멈추고 장치 운영 절차를 별도로 검토한다.

양쪽 root shell에서 D를 bud05 `$M/bundle/modules`, bud04 `$R/bundle/modules`로 설정한다.
이전 mapper가 남아 있다면 refcount0이고 VM0임을 확인한 뒤에만 먼저 내린다.

```bash
# 목적: 같은 내부 KVM ABI/CRC를 가진 두 모듈로 교체 (각 host 1–2분).
# 이전 mapper가 실제 적재돼 있을 때만: "${N[@]}" rmmod pool_memory_module
"${N[@]}" rmmod kvm_intel
"${N[@]}" rmmod kvm
"${N[@]}" insmod "$D/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
"${N[@]}" insmod "$D/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
"${N[@]}" sh -c 'cat /sys/module/kvm/srcversion; cat /sys/module/kvm/parameters/dax_nested_root_sync'
"${N[@]}" dmesg --ctime | tail -40
# root shell의 memlock 한도. 로컬 tier chunk를 populate/mlock하는 데 필요하다.
ulimit -l unlimited
```

예상 KVM srcversion과 두 build ID는 build-evidence/preflight가 검사한다.
unknown symbol/version mismatch는0이어야 한다. kvm_amd/예상 밖 holder가 있으면 중단한다.
VM INIT 전에는 ept_adopt가 NULL이고 일반 VM은 원래 KVM 경로를 따른다.
기존 mapper PFN write-fault 예외는 제거했다.

권한은 `/dev/kvm`, `/dev/dax62.0`, `/dev/dax63.0`의 read/write다. runner의 실행 단계는
KVM ioctl의 CAP_SYS_ADMIN과 전체 proc/fuser 가시성이 필요하므로 양쪽 root로 실행한다.
새 device node나 mapper 권한 설정은 필요 없다. 비root preflight에는 장치 open 권한이 필요 없다.

되돌리기: 자기 worker가 모두 종료되고 refcount0인 뒤 NUMA0에서 `rmmod kvm_intel`,
`rmmod kvm`, `modprobe kvm`, `modprobe kvm_intel`을 순서대로 실행한다.
원래 parameter도 복구하고 stock build ID/srcversion과 `/dev/kvm`을 확인한다.
memlock 변경은 전용 shell 종료로 끝난다.

## run 초기화와 전체 suite

`metal.py run`은 VM 생성 전에 B run 경로를 원자 예약한다. 이미 있으면 거절한다.
양쪽에 FC/QEMU/KVM VM fd가 없고 선택 장치를 연 프로세스가 없어야 한다.
proc 접근 실패, fuser 오류도 거절한다. 그 뒤 A가 EPT16MiB와 metadata64MiB만 **0으로 채우고
clwb+sfence**한다. 완료 후 B가 같은 범위를 **clflushopt+mfence**한다. RAM은 초기화하지 않는다.
각 범위·명령·실제 cache line 수·시각이 report.initialization에 남는다.
외부 cxl-reset 도구는 필요 없다. 초기화는 해당 예약 영역의 이전 내용을 버리며 되돌릴 수 없다.
다른 데이터가 있는 장치에서는 실행하지 않는다. 실패한 run 디렉터리는 재사용하지 않는다.

root evidence를 합친다. suite는 각 trial 전 root-check를 새로 실행해 1시간 유효 기간을 갱신한다.

```bash
"${N[@]}" runuser -u ijkim -- ssh bud04 "numactl --cpunodebind=0 --membind=0 cat $R/root-B.json" > "$M/root-B.json"
"${N[@]}" python3 - "$M" <<'PY'
import json,pathlib,sys
p=pathlib.Path(sys.argv[1])
(p/'root.json').write_text(json.dumps({r:json.loads((p/('root-'+r+'.json')).read_text()) for r in ['A','B']}))
PY
"${N[@]}" python3 "$V/metal.py" preflight "${P[@]}" "${H[@]}" --bundle "$M/bundle" --output "$M/preflight-root.json"
# 단일 smoke (먼저 검토할 때, 전체 suite와 다른 새 output 경로).
"${N[@]}" python3 "$V/metal.py" run "${P[@]}" "${H[@]}" --bundle "$M/bundle" \
  --root-evidence "$M/root.json" --workload dirty --vcpus 1 --iterations 1 --hashes --output "$M/review-smoke"
# 오늘과 같은 전체 순서. iterations200은400hop. output은 양쪽에 없는 새 이름.
"${N[@]}" python3 "$V/metal.py" suite "${P[@]}" "${H[@]}" --bundle "$M/bundle" \
  --root-evidence "$M/root.json" --iterations 200 --output "$M/suite-01" > "$M/suite-01.log" 2>&1
```

순서: smoke → dirty1·2vCPU 각400hop → race2vCPU400hop → tier-smoke →
RAM invalidate/writeback·EPT invalidate/writeback·release background invalidate 생략5종 →
원본 SWE3개 → hash off timing4개 설정, 설정마다 adopt/빈EPT ABAB 각400hop이다.
설정은 1 thread(CPU4), 8 thread(CPU4–11), 8 thread+preclean/선무효화,
8 thread+release-invalidate다. 29 trial이며 iterations=200은 각 방향200회(400hop)다.
예상 전체45–90분(측정 전 추정), timeout이나 SWE 부하에 따라 더 걸릴 수 있다.
timing은 총6400hop이며 대략15–30분, hash trial 약10–20분, 나머지는 boot/초기화/SWE다.
SWE는 Gin3741, PHP-CS-Fixer8331, MicroPython13039 원본 heavy 경계와 verifier를 쓴다.
시간 구간은 quiet.lock 독점이다. suite.json과 각 report/verification/raw log를 보존한다.

정상 통과: report.passed, guest 오류0, RAM hash·adopt 전후 사용 EPT hash 일치, SWE verifier 통과.
오류 주입 통과: VMM의 `METAL_HASH_REJECT guest_stopped=true`와 cleanup 성공을 확인한다.
SSH/boot 오류는 검출 성공으로 세지 않는다. 미검출이나 일반 실패가 있으면 suite를 중단한다.
cache eviction 때문에 생략이 항상 값 오류를 만든다는 보장은 없다.
실패한 worker는 재개하지 않고 자기 PID/starttime이 일치하는 프로세스만 정리한다.

run 시작에 `metal.py agent`를 host마다 하나씩 띄운다(A local subprocess, B host_command SSH).
agent의 stdin/stdout은 JSON line이고 stdout에는 프로토콜만 쓴다. 두 agent가 TCP 하나를
run 종료까지 유지하고 TCP_NODELAY를 쓴다. hop 동안 controller는 source에 명령1개/결과1개만
주고받는다. API/FIFO/guest event/packet/ACK/preclean도 agent가 처리한다.
`send`/`receive` per-hop entrypoint는 제거했다. setup·boot·cleanup의 SSH는 유지한다.
fc.log는 offset과 미완성 line을 보존하며 0.5ms마다 새 부분만 읽는다.
TCP packet/ACK와 준비 worker의 공개 VMM 상태 packet 형식은 유지한다. 소유자는 RAM 내려쓰기·기록 발행 →
KVM release → EPT 내려쓰기 → released(host,세대) 내려쓰기 → packet 파일 완성 → agent 송신 순서다.
agent는 송신 완료 뒤 `EptAdoptRetire` API로 옛 worker를 정리한다. 수신 import는 동시에 진행한다.
source는 export 뒤 재개할 수 없다. retire를 생략해도 다음 import가 먼저 정리를 완료한다.
받는 쪽은 RAM/EPT/marker 무효화와 packet 대조 → 자신을 owner로 내려쓰기 → adopt/복원 → 재개한다.
강제 SIGBUS 차단 대신 VMM 협력에 의존하는 차이는 [EPT_ADOPT.md](EPT_ADOPT.md)에 있다.

## 재빌드와 비root 재검증

```bash
"${N[@]}" nice -n 19 flock -s .codex-runs/quiet.lock python3 "$V/metal_build.py" --output "$M/host-new"
CXL_LAB_FC_SOURCE="$M/fc" CXL_LAB_KERNEL_SOURCE="$M/host-final/source" \
  "${N[@]}" nice -n 19 flock -s .codex-runs/quiet.lock bash "$V/build.sh" test
"${N[@]}" python3 "$V/metal.py" dry-run "${P[@]}" --bundle "$M/bundle" --output "$M/dry-repeat.json"
"${N[@]}" python3 "$V/metal.py" preflight "${P[@]}" --bundle "$M/bundle" \
  --remote-root "$R" --output "$M/preflight-repeat.json"
```

host module tree는 현재 Niagara header/config/symvers의 private 사본을 쓴다.
guest 전체 빌드는 별도 순수 DCD `guest-source`와 `guest-build`를 쓴다.
외부 `/Serverless` tree에서는 make를 실행하지 않는다. 코드의 실제 장비 경로가 기준이며
mapper를 전제로 한 nested lab과 dirty_oracle의 실행 호환성은 복구하지 않는다.

## 실행 옵션과 측정

- `--flush-cpus 4`(기본): 한 cache worker를 CPU4에 고정. `--flush-cpus 4-11`은8개.
  `FC_FLUSH_CPUS`가 worker affinity를 정한다. 빈 env는 기존 호출 thread 직렬 경로다.
  각 thread가 자기 범위의 clwb/clflushopt 뒤 fence하고 join한다. vCPU는2+i,
  본 thread와 agent는0,1, ACK observer는12다. preflight/실제 affinity 모두 NUMA0를 요구한다.
- `--preclean`: guest heartbeat 검증·payload 쓰기가 끝난 뒤 running source의 dirty를
  발행하고, peer에 manifest를 TCP로 보내 선무효화한다. export에서는 이후 쓰기만 처리한다.
- `--release-invalidate`(기본 꺼짐): packet 송신 뒤 retire가 guest HVA를 PROT_NONE으로 만들고,
  VMM background thread가 populate된 view의 RAM 전체를 비운다. 다음 import는 아직 진행 중이면
  join하고 완료 표시를1회 소비해 RAM만 생략한다. EPT/metadata/mailbox 정리는 항상 한다.
  `--fail release-invalidate --release-invalidate --hashes --workload dirty`는 background만 생략한다.
- `--heartbeat-poll-us 50`(기본,1..100): guest dirty heartbeat의 usleep을 제어한다.
  guest 인식은 acknowledged이고 payload 검증·재쓰기는 그 뒤다. race는 기존50us polling이다.
  host는 resume 직후 observer에서25us 간격으로5초까지 확인한다. watcher 생성/스케줄 지연도
  관측 ACK에 포함되므로 실제 첫 guest instruction과는 차이가 있다.
- `--measure`와 `--hashes`는 함께 쓸 수 없다. fault는 hashes를 요구한다. timing launch는
  상속된 `FC_DIRTY_ORACLE`, `FC_DIRTY_OUTPUT`, proof/bench 설정을 지우고 필요한 설정만 넣는다.

`RESTORE_TIMING`에는 Linux CLOCK_MONOTONIC의 start_ns/end_ns와 stamps_ns가 있다.
export의 pause_request/packet_ready, import의 시작과 resume를 보존한다.
`GUEST_ACK_JSON {import_start,resume,ack,epoch}`는 같은 host 시계다(5초 실패 시 ack=null).
agent는 실패 ACK를 통과시키지 않는다. guest heartbeat 없는 SWE는 observer를 만들지 않는다.
그 hop은 endpoint=resume로 표시하며 guest ACK 시간으로 해석하지 않는다.

report의 timing hop은 다음 성분을 저장한다.

```
source_pause_to_sent_ns = source packet sendall 완료 - VMM pause_request
transport_estimate_ns   = source agent run-start RTT 중앙값 / 2
receiver_packet_to_ack_ns = destination guest ACK - destination frame 수신 완료
stop_ns = 위 세 항의 합
```

서로 다른 host의 절대 시각을 빼지 않는다. RTT는 방향별21회 agent ping/ACK 측정이며,
network·agent scheduling·JSON 비용이 포함된 추정이다. 비대칭 전송과 scheduling 때문에
정확한 물리적 downtime의 상한/하한은 아니다. source packet 준비, export/API 반환과 송신 사이,
수신 파일 쓰기/API와 resume/ACK까지의 모든 local 간격은 포함한다.
`controller_pause_to_verified_ns`는 controller 명령 직전→guest 검증·payload 재쓰기 확인까지의
별도 값이다. `release_rcu`와 hop release_receipts는 KVM 기다림/생략 횟수다.
`RELEASE_INVALIDATE_JSON`과 `NONCOHERENT_JSON.release_clean`은 background 완료와 RAM 생략 증거다.

## agent 실패와 복구

agent 연결/ACK/HTTP/guest event가 실패하면 해당 run을 중단한다. source를 Resume하지 않는다.
runner는 자기 agent를 종료하고 기존 PID+starttime 검사로 양쪽 자기 VMM만 정리한다.
그 뒤 앞의 stock-module 복구 절차를 따른다. orphan이 남으면 worker의 fc.pid와 /proc starttime을
운영자가 대조한 뒤 그 PID만 종료한다. 양쪽 VM/fd/장치 사용자0 확인 후 새 output 경로에서
초기화한다. 이전 epoch/clean 표시나 TCP 연결은 재사용하지 않는다. crash recovery/동시 claim은 없다.

## 27d v2 선택 실행

27d의 독립 bundle은 `20261124-v2/bundle`, bud04는 `v2-20261124/{code,bundle}`다.
27c lane 변경은 포함하지 않는다. `--dirty-mib N`은0..1024(기본256), 0은 payload 없는
heartbeat이며 예약 범위는 실행 전 검사한다. `--preclean --release-invalidate` 조합을 지원한다.
두 옵션의 범위와 fault 검출 조건은 [NONCOHERENT.md](NONCOHERENT.md)의27d 절을 따른다.

`suite --only REGEX`는 case 이름에 regex search를 적용한다. invalid regex나0개 선택은
VM/remote run 생성 전 거절한다. 옵션 생략은 기존29개와 v2의51개를 모두 실행한다.
기존 case의 옵션과 순서는 그대로다. v2 정확성3개는 hashes·2vCPU·200 iteration이며,
시간48개는 hashes off·2vCPU·CPU4 한 개, 각 설정 adopt/빈EPT A1 B1 A2 B2 순서다.
256MiB는 base/preclean/release-invalidate/combo 각200 iteration,
0/4/16/64MiB는 base/combo 각100 iteration이다. iteration은 왕복이므로 총12,800hop이다.

운영자 root shell의 기존 P/H/N 변수와 module/root 검사 절차를 사용하되 경로를 바꾼다.
27d worktree를 독립 실행하는 명령이며, 27c와 병합 후에는 그 checkout의 V를 지정한다.

```bash
V=/home/ijkim/agent-sandbox-cxl-wt/27d/implementation/virtual_machine
M=$V/.local/metal/20261124-v2
R=/home/ijkim/agent-sandbox-cxl-metal/v2-20261124
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
# root evidence는 기존 runbook대로 새 M/root.json에 생성한다.
"${N[@]}" python3 "$V/metal.py" suite "${P[@]}" "${H[@]}" --bundle "$M/bundle" \
  --root-evidence "$M/root.json" --only '^v2-(dirty|race|fault)-' \
  --output "$M/v2-correct-01" > "$M/v2-correct-01.log" 2>&1
"${N[@]}" python3 "$V/metal.py" suite "${P[@]}" "${H[@]}" --bundle "$M/bundle" \
  --root-evidence "$M/root.json" --only '^v2-time-' \
  --output "$M/v2-time-01" > "$M/v2-time-01.log" 2>&1
```

예상 시간은 `.codex-runs/27d.report.md`의 계산을 참조한다. hashes fault가 검출되지 않거나
warm combo import RAM line 수가0이 아니면 중단한다. source의 preclean 이후 잔여 dirty는
실제 line 수로 보고하며, idle도 kernel/heartbeat 때문에 전체 RAM 정리가0임을 뜻하지 않는다.
