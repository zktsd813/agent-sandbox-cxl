# bud05 ↔ bud04: metal hand-off runbook (30d)

30d는 NUMA driver·guest payload·보고 수집을 준비한다. 실제 측정은 합친 30a/30b/30c binary로 운영자 root가 실행한다.
아래 module 적재, root 검사, DAX mmap, 실제 suite는 Claude 검토 후 사용자 승인 범위에서 실행한다.
Codex는 로컬·원격 모두 sudo, module/sysfs 변경, DAX open을 하지 않는다.

두 host에서 같은 CXL byte의 HPA가 같아야 한다. 주소 보정은 없다.
Region0, dax32, 다른 세션의 VM·프로세스·파일을 건드리지 않는다. NFS와 중첩 lab은 쓰지 않는다.
모든 명령은 NUMA0에서 실행한다. 빌드는 nice19·공유 quiet.lock·8 jobs다.

## 산출물과 배치

- bud05: `implementation/virtual_machine/.local/metal/20261124-fast/`
- bud04: `/home/ijkim/agent-sandbox-cxl-metal/fast-20261124/{code,bundle,runs}/`
- 모듈: 각 bundle의 `modules/{kvm.ko,kvm-intel.ko}`. mapper 모듈과 `/dev/cxl_pool`은 없다.
- 소스 보존: annotated tag `vm-pre-mapper-removal-20261123` (37ae490), push하지 않음.
- hash: bundle `SHA256SUMS`, module 감사: bud05 `host-final/build-evidence.json`.

| 내용 | 장치 | 장치 안 offset | 크기 | HPA |
|---|---|---:|---:|---:|
| guest RAM | dax62.0 | 0 | 2 GiB | `0x4780000000` |
| EPT 표 | dax63.0 | 1968 MiB | 16 MiB | `0x487b000000` |
| metadata (owner/log/mailbox) | dax63.0 | 1984 MiB | 64 MiB | `0x487c000000` |

RAM은 고정 HVA `0x400000000000`에서 직접 MAP_SHARED한다.
RAM이 두 장치에 걸치면 예약한 HVA에 MAP_FIXED로 이어 붙인다. memslot은 하나다.
node0=0이면 GPA page i의 집은 RAM 시작 offset + i×4096이다. NUMA 모드는 아래 30d 절의 homes를 쓴다.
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
   --memory-mib 2048 --ept-device dax63.0 --ept-offset 2063597568
   --metadata-device dax63.0 --metadata-offset 2080374784)
# 기존 ijkim SSH key로 연결하고 원격 실행만 운영자의 승인된 root 권한 사용.
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n'
   --remote-root "$R")
"${N[@]}" python3 "$V/metal.py" plan "${P[@]}"
```

비root 준비 점검은 `--ssh-command ssh --remote-exec-prefix ''`로 실행한다.
`inspect/preflight`는 proc/sysfs·일반 파일만 읽고 DAX/KVM을 열지 않는다.
커널·microcode·cmdline(root UUID 제외)·SMT·CPU core·자산 hash가 같아야 한다.
node0의 MemFree + Inactive(file)는 host별 예산8GiB + 여유4GiB 이상이어야 한다. controller0–1, vCPU2–3을 쓴다.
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
양쪽에서 선택 lane 장치를 연 프로세스가 없어야 한다.
root 가시성과 fuser 오류도 거절한다. 다른 lane의 VM은 허용한다. 그 뒤 A가 EPT16MiB와 metadata64MiB만 **0으로 채우고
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
설정은 1 thread(CPU4), 8 thread+preclean/선무효화,
8 thread+release-invalidate다. 기존25 trial이며 iterations=200은 각 방향200회(400hop)다.
예상 전체45–90분(측정 전 추정), timeout이나 SWE 부하에 따라 더 걸릴 수 있다.
기존 timing은 총4800hop이며 대략15–30분, hash trial 약10–20분, 나머지는 boot/초기화/SWE다.
SWE는 Gin3741, PHP-CS-Fixer8331, MicroPython13039 원본 heavy 경계와 verifier를 쓴다.
시간 구간은 quiet.lock 독점이다. suite.json과 각 report/verification/raw log를 보존한다.

정상 통과: report.passed, guest 오류0, RAM hash·adopt 전후 사용 EPT hash 일치, SWE verifier 통과.
오류 주입 통과: VMM의 `METAL_HASH_REJECT guest_stopped=true`와 cleanup 성공을 확인한다.
SSH/boot 오류는 검출 성공으로 세지 않는다. 미검출이나 일반 실패도 기록해 나머지 case를 계속하고 마지막에 실패를 모은다. smoke 실패는 중단한다.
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

## 27c: 여러 장치 쌍의 lane suite

`--lane N`만으로 장치·offset·port·CPU·run 경로·API socket을 정한다.
명시한 배치나 port가 lane과 다르면 거절한다. 기존 명시적 배치도 계속 읽지만,
여러 장치 쌍을 동시에 돌릴 때는 반드시 lane을 사용한다.

| Lane | RAM (2 GiB) | EPT / metadata | TCP | 본 thread / agent | vCPU | ACK observer | 기본 flush |
|---|---|---|---|---|---|---|---|
| 0 | dax62.0 | dax63.0 | 19124 | 0–1 | 2–3 | 7 | 4 |
| 1 | dax60.0 | dax61.0 | 19125 | 8–9 | 10–11 | 15 | 12 |
| 2 | dax58.0 | dax59.0 | 19126 | 16–17 | 18–19 | 23 | 20 |

모든 lane에서 EPT는 두 번째 장치 offset1968MiB의16MiB, metadata는 offset1984MiB의64MiB다. CXL 창은 span [0,4016MiB)다.
각 lane은 CPU8N..8N+7만 사용한다. NUMA1 및 SMT sibling64–95를 사용하지 않는다.
`flush8` 팔은 guest가 멈춰 있는 동안 자기 lane의8개 CPU를 모두 사용한다.
lane0 시간 팔의 flush8 배치는0–7이다(26번의4–11에서 변경). 기본1-worker와 observer는 분리한다.
Firecracker는 boot 전부터 `FC_VCPU_CPU`, `FC_ACK_CPU`, `FC_FLUSH_CPUS`를 받는다.
ACK 환경변수를 지원하도록 새 Firecracker를 빌드했으므로 **26 bundle 전체를 그대로 쓰면 안 된다**.
28 병합 bundle은 guest·shared-probe·initramfs를27d에서, KVM 모듈은26과 같은 byte로 재사용한다.
Firecracker는 FC_ACK_CPU와 preinvalidate release 표시 처리를 합친 patch로 다시 빌드한다.

`run --lane 1 --output "$M/example"`의 실제 디렉터리는 `$M/example/lane1`이다.
suite는 `$M/suite-01/laneN/<case>`를 쓰며 원격도 같은 상대 경로다.
API socket은 `/tmp/fcm-lN-<run-directory-hash>.sock`이다.
다른 lane의 Firecracker나 KVM refcount가 있어도 자기 lane 장치가 비어 있으면 admission을 통과한다.
모듈 identity/holders, NUMA/core, HPA/resource/iomem, root evidence 검사는 유지한다.
각 초기화는 자기 EPT/metadata 범위만 zero/writeback 및 peer invalidate한다.
모듈 교체 단계에서는 여전히 host 전체 VM0·refcount0 조건을 지켜야 한다.

### bud04 dax58–61 준비 — Claude가 운영자 root shell에서 실행

Codex는 아래 명령을 실행하지 않았다. 대상4개 장치의 기존 데이터는 폐기된다.
먼저 `daxctl list -d dax58.0 -M` 등으로 상태와 해당 memory block이 **모두 offline**인지 확인한다.
online block, 다른 사용자가 있거나 장치별 범위를 확정할 수 없으면 중단한다.
공유 region 전체나 cxl_pci를 재probe하지 않고 지정4개 장치만 바꾼다.

```bash
# bud04, 운영자 root, NUMA0. 각 장치의 fuser는 출력 없이 rc=1이어야 한다.
numactl --cpunodebind=0 --membind=0 bash -e <<'ROOT'
for n in 58 59 60 61; do
    d=dax${n}.0
    daxctl list -d "$d" -M
    # 앞서 해당 kmem memory block 전체의 offline을 확인한 경우만 전환한다.
    # kmem에는 /dev node가 없을 수 있다. --force/자동 memory-offline을 쓰지 않는다.
    if test "$(basename "$(readlink -f "/sys/bus/dax/devices/$d/driver")")" = kmem; then
        daxctl reconfigure-device --mode=devdax "$d"
    fi
    # devdax node가 생긴 뒤 점유 검사. fuser 오류/사용 중은 중단한다.
    set +e
    out=$(fuser -v "/dev/$d" 2>&1); rc=$?
    set -e
    test "$rc" = 1 && test -z "$out"
    # align은 driver가 붙어 있으면 -EBUSY이므로 먼저 해당 device만 unbind.
    driver=$(readlink -f "/sys/bus/dax/devices/$d/driver")
    test "$(basename "$driver")" = device_dax
    printf '%s' "$d" > "$driver/unbind"
    printf '4096' > "/sys/bus/dax/devices/$d/align"
    printf '%s' "$d" > /sys/bus/dax/drivers/device_dax/bind
    test "$(cat "/sys/bus/dax/devices/$d/align")" = 4096
    test "$(cat "/sys/bus/dax/devices/$d/size")" = 2147483648
    test "$(basename "$(readlink -f "/sys/bus/dax/devices/$d/driver")")" = device_dax
    ls -l "/dev/$d"
done
ROOT
```

daxctl이 없으면, **offline을 확인한 해당 장치에 한해** `/sys/bus/dax/drivers/kmem/unbind`에
장치 이름을 쓴 뒤 align4096, device_dax/bind 순서로 진행한다. driver가 이미 없으면 unbind는 생략한다.
align/bind 실패 시 suite를 시작하지 않는다. 원래 driver/align을 기록해 두고, 원복이 필요하면
자기 VM0·장치 점유0에서 device_dax/unbind → 원래 align → kmem/bind로 되돌린다.
이 과정에서 memory를 online하지 않는다. 데이터는 복구되지 않는다.

### 실행과 비교

27c의 배포 경로는 아래와 같다. module 적재·root 증거는 위 운영 절차를 따른다.
`preflight`는 비root에서 가능하다. suite는 각 case 앞에 양쪽 root-check를 새로 수행하므로
별도 `--root-evidence` 인자는 필요 없다. 단일 `run`은 기존처럼 해당 lane의 root evidence가 필요하다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/28
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-merged
R=/home/ijkim/agent-sandbox-cxl-metal/merged-20261124
N=(numactl --cpunodebind=0 --membind=0)
# 비root: sudo/prefix 없이 inspect/preflight만.
for lane in 0 1 2; do
    "${N[@]}" python3 "$V/metal.py" plan --lane "$lane"
    "${N[@]}" python3 "$V/metal.py" preflight --lane "$lane" --peer bud04 \
      --remote-root "$R" --bundle "$M/bundle" --output "$M/preflight-lane${lane}.json"
done
# 아래는 모듈·장치·memlock 준비가 끝난 운영자 root shell에서만 실행.
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" \
  --bundle "$M/bundle" --iterations 200 --output "$M/suite-01" > "$M/suite-01.log" 2>&1
# 1-lane 비교는 --lanes 0, 반드시 다른 새 output으로 실행한다.
"${N[@]}" python3 "$V/metal_report.py" \
  /home/ijkim/agent-sandbox-cxl-latest/implementation/virtual_machine/.local/metal/20261123-mapper-free/suite-01 "$M/suite-01" \
  --json "$M/comparison.json" --markdown "$M/comparison.md"
```

suite 순서는 smoke(lane0 단독) → 정확성15case 공유 queue → timing60case(lane0 순차)다.
빈 lane이 다음 case를 받는다. 정확성 실패도 모아서 마지막에 nonzero로 보고하고 시간 팔까지 진행한다.
선택 목록에 smoke가 있을 때만 먼저 실행하고, smoke 실패는 즉시 중단한다. 시간 case 시작 전에는 양쪽 **모든 선택 lane 장치**가 비었는지도
확인하므로 cleanup 실패로 VM이 남으면 시간 VM은 만들지 않는다.
`suite.json`은 case별 lane, 시작/끝 Unix wall ns, CLOCK_MONOTONIC duration ns, 결과·실패를 남긴다.
같은 code 경로의 lab.lock으로 suite는 독점하며, 단일 run끼리는 lane lock으로 분리한다.
quiet.lock은 정확성에서 공유·시간에서 독점이다. 서로 다른 checkout의 lock은 공유되지 않으므로
한 실험 coordinator/code 경로만 사용한다.

비교 표는 case별 hop/hash 기록·불일치/guest 오류/fault 문구/SWE verifier를 보여 준다.
시간은 adopt/baseline × 옵션 × 방향으로 중앙값·선형 보간 p90을 낸다.
각 trial의 첫 hop만 별도 `first` 집계하며 `steady`에서는 뺀다.
26 이후의 stop_ns·성분·guest ACK monotonic 시각, VMM export/import 단계와 마지막 mark 뒤 꼬리,
RAM line 수/시간, controller pause→verified를 포함한다.
27d의 ram_maintenance, preinvalidate release_clean/lines도 집계하며 dirty MiB별 열을 따로 낸다.
26 이전은 stop/guest ACK를 비우고 TCP ACK 대기를 별도 열로 남긴다.
JSON은 ns/line 원래 단위, Markdown 시간은ms다. host 간 절대 monotonic 시각은 서로 빼거나 비교하지 않는다.

26의45–90분 추정에서 시간 구간15–30분은 병렬화되지 않는다.
정확성 나머지30–60분이 균등하다면3 lanes는25–50분 정도다. boot/SWE 편차,
공유 CXL 대역폭 때문에 실측은 달라진다. 총3배 빨라진다고 가정하지 않는다.
## 27d v2 선택 실행

28 병합 bundle은 `20261124-merged/bundle`, bud04는 `merged-20261124/{code,bundle}`다.
`--only`와 `--lanes`를 함께 쓴다. `--dirty-mib N`은0..1024(기본256), 0은 payload 없는
heartbeat이며 예약 범위는 실행 전 검사한다. `--preclean --release-invalidate` 조합을 지원한다.
두 옵션의 범위와 fault 검출 조건은 [NONCOHERENT.md](NONCOHERENT.md)의27d 절을 따른다.

`suite --only REGEX`는 case 이름에 regex search를 적용한다. invalid regex나0개 선택은
VM/remote run 생성 전 거절한다. 옵션 생략은 기존25개와 v2의51개, 총76개를 실행한다.
기존 `time-flush8-*` 4개는 기본 목록에서 제외했다(수동 `--flush-cpus` 옵션은 유지). v2 정확성3개는 hashes·2vCPU·200 iteration이며,
시간48개는 hashes off·2vCPU·lane0 CPU4 한 개, 각 설정 adopt/빈EPT A1 B1 A2 B2 순서다.
256MiB는 base/preclean/release-invalidate/combo 각200 iteration,
0/4/16/64MiB는 base/combo 각100 iteration이다. iteration은 왕복이므로 총12,800hop이다.

운영자 root shell의 기존 P/H/N 변수와 module/root 검사 절차를 사용하되 경로를 바꾼다.
v2 정확성은 세 lane 공유 queue, 시간은 lane0 단독으로 실행한다. 실행 중인 다른 suite가 끝난 뒤 시작한다.

```bash
V=/home/ijkim/agent-sandbox-cxl-wt/28/implementation/virtual_machine
M=$V/.local/metal/20261124-merged
R=/home/ijkim/agent-sandbox-cxl-metal/merged-20261124
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
# root evidence는 기존 runbook대로 새 M/root.json에 생성한다.
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" --bundle "$M/bundle" \
  --only '^v2-(dirty|race|fault)-' \
  --output "$M/v2-correct-01" > "$M/v2-correct-01.log" 2>&1
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" --bundle "$M/bundle" \
  --only '^v2-time-' \
  --output "$M/v2-time-01" > "$M/v2-time-01.log" 2>&1
```

예상 시간은 `.codex-runs/27d.report.md`의 계산을 참조한다. hashes fault가 검출되지 않거나
warm combo import RAM line 수가0이 아니면 중단한다. source의 preclean 이후 잔여 dirty는
실제 line 수로 보고하며, idle도 kernel/heartbeat 때문에 전체 RAM 정리가0임을 뜻하지 않는다.


## 30d guest NUMA driver

`GUEST_NUMA_PLAN.md`의 고정 인터페이스를 따른다. `--node0-mib 0`(기본)은
SRAT/SLIT/pool env를 넘기지 않으며 기존 고정 RAM 집을 유지한다. lane EPT/metadata 위치와
`FC_CXL_WINDOW_BYTES=4211081216`은 모든 실행에 적용한다. `plan --lane N --node0-mib 1024`로
DAX를 열지 않고 배치와 host별 env를 볼 수 있다. 예전 offset0/16MiB 배치는 preflight 전에 거절한다.

`--node0-mib N`은 2MiB 배수, 4MiB 이상, RAM 미만이며 RAM은3GiB 이하다.
`FC_GUEST_NODE0_BYTES=N*MiB`, `FC_GUEST_SLIT_REMOTE=14`(`--slit-remote`로 변경),
`FC_POOL_FREE=offset:bytes,...`를 넘긴다. pool [0,N0) ∪ [RAM,4016MiB)를 2MiB로
나눈 정렬 목록에서 A가 아래 절반, B가 위 절반을 갖는다. N0=1024이면1496개를748개씩 갖는다.
`FC_POOL_STATE`는 hashes on, measure off인 정확성 실행에만 넘긴다.

NUMA hop에는 `--demote-before-hop`을 함께 준다. 대기 중 `chunks=[],eager=true` tier 요청으로
node0을 내린 뒤 resume → preclean(선택) → export/import → guest 확인 → pool 보존 확인 →
`--promote-node0`이면 도착 VM의 `[0,N0/2MiB)`를 eager promote한다. tier마다 필요한 pause/resume은
agent가 수행하고 `demotion/promotion.{receipt,control_ns,paused_ns}`에 따로 남긴다.
`paused_ns`는 pause API 응답부터 resume API 응답까지, `receipt.total_ns`는 VMM tier 처리 시간이다.
hop `stop_ns`는 source pause부터 receiver ACK까지이고 tier 시간은 포함하지 않는다.

부팅 guest init은 `GUEST_NUMA_JSON {"nodes":[{"node":0,"cpulist":"0-1",
"mem_total_kib":...,"mem_free_kib":...,"distance":[10,14]},...]}`를 serial에 한 번 쓴다.
driver는 node0 CPU와 CPU 없는 node1, 양쪽 MemTotal>0, SLIT을 확인한다. `metal_build.py --package`는
NUMA/ACPI_NUMA/X86_64_ACPI_NUMA가 켜진 guest kernel을 요구하고 새 probe/init/controller를 cpio에 넣는다.
`--kvm-header PATH`로 합친 KVM ABI의 kvm_dax.h를 명시할 수 있다. 이전 cpio를 그대로 쓰면 안 된다.

정확성에서 [N0−2MiB,N0), [N0+2MiB,N0+4MiB)를 memmap 예약한다. seed한 뒤 매 hop마다
실제 C probe가 두2MiB 영역 전체를 검사하고 다음 epoch pattern으로 쓴다. 결과는 `numa_guest`에 남는다.
시간 실행은 두 영역을 예약하거나 검사하지 않는다. `--dirty-node 0|1`(기본1)로 dirty 영역을 고른다.
node0 dirty는128MiB, node1 dirty는N0+128MiB에서 시작한다(legacy는128MiB).
크기가 선택 node를 벗어나거나 예약 영역과 겹치면 boot 전에 거절한다. NUMA suite는64MiB를 쓴다.

매 정상 정확성 hop 뒤 양쪽 pool-state를 읽어 freeA/freeB/active VM homes 각각 중복이 없고
서로 겹치지 않으며 합집합이 원래 pool과 같은지 검사한다. inactive source의 homes 사본을
두 번째 owner로 세지 않는다. counts와 raw snapshot 파일 참조는 `pool_conservation`에 보존하고 promote 뒤에도 `pool_after_promotion`으로 전량 반환을 검사한다.
`homes-tamper`는 실행 실패와 `METAL_HOMES_REJECT guest_stopped=true`가 모두 있어야
`detected-stopped`다. hash reject, API 오류, timeout만으로는 성공 처리하지 않는다.

NUMA 실행과 시간 실행의 root agent는 자신의 fc.pid에 해당하는
`/sys/kernel/debug/kvm/<pid>-<fd>/pf_fixed` 한 개를 읽는다. import API 내부에서 resume하므로
preinvalidate 때 receiver retire/prepared 상태에서 첫 값을 읽고, guest heartbeat_check 뒤에 다시 읽는다.
preclean이 없는 팔은 source export/pause 전에 prepare-import를 보내 같은 idle 상태에서 읽는다.
그 사이 stopped import 준비에서는 vCPU가 실행되지 않는다. path/raw counter/host-local ns/delta를 기록한다.
이 구간에는 import 내부 작업과 guest 확인 명령의 EPT fault도 포함된다. 정확한 resume 직전 hook이
필요하면 FC 범위에서 별도 논의해야 한다. 읽기 실패나 counter identity 변경은 실패 처리한다.
첫 debugfs 읽기는 source pause 전에 끝나므로 `stop_ns`에 들어가지 않는다. debugfs 준비는 운영자가 맡는다.

`EPT_TIER_JSON`, import `stages_us.map_homes`/`homes`/`map_calls`, preinvalidate `premapped`를 수집한다.
import homes는 manifest의 전체 node0 집 수이며, map_calls는 이번 Import가 실제 수행한 mmap 수다. VM 소유 homes는 성공한 내리기 영수증과
정확성 pool-state로 구분한다. CXL 시간선은 controller monotonic clock에서 boot/demote/import/promote 뒤
관측하며 `(RAM−N0)+VM homes×2MiB`다. 두 host의 free pool/EPT/metadata는 VM 사용량에 더하지 않는다.

### 선택할 case와 실제 root 명령

- `^numa-(correct|homes|regression)`4개: N0=1GiB에서 node0/node1 dirty 각각200왕복 hashes on combo,
  homes-tamper2왕복(첫 거절에서 종료), N0=0 회귀200왕복. 기존 lane queue로 병렬 실행한다.
- `^numa-time-`20개: N0=0/256/1024 × node0/node1 dirty(0은 한 종류) × combo × adopt/빈EPT ABAB.
  모두200왕복, hashes off, lane0만 순차 실행하고 앞선 correctness cleanup 뒤 barrier를 둔다.
- `^numa-swe-`2개: 선택 Gin SWE trace, N0=256/1024. 각 명령 직전/직후 node meminfo를 serial JSON과
  guest archive의 `numa-*.meminfo`에 남긴다. 기본 `--only '.*'`에서는 이2개를 제외한다.

병합 FC는 `enabled()`로 NUMA tier를 허용하고 baseline에서는 kernel tier ioctl을 생략한다.
새 backing의 MAP_FIXED notifier와 정상 KVM fault로 빈 EPT를 채운다. 실제 두 host 시간 검증은 운영자 실행으로 남는다.

아래는 합친 FC/KVM과 새 cpio를 포함한 bundle을 **운영자가 준비한 뒤** 실행할 명령이다.
경로는30d worktree 기준이며 bud04의 새 경로에 같은 code/bundle을 배포해야 한다.
다른 session 디렉터리와 VM을 재사용하거나 정리하지 않는다. 이 명령은 Codex가 실행하지 않았다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/30d
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261124-numa
R=/home/ijkim/agent-sandbox-cxl-metal/numa-20261124
N=(numactl --cpunodebind=0 --membind=0)
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n' --remote-root "$R")
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 1 2 "${H[@]}" --bundle "$M/bundle" \
  --only '^numa-(correct|homes|regression)' --output "$M/numa-correct-01"
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" --bundle "$M/bundle" \
  --only '^numa-time-' --output "$M/numa-time-01"
# 선택 placement trace:
"${N[@]}" python3 "$V/metal.py" suite --lanes 0 "${H[@]}" --bundle "$M/bundle" \
  --only '^numa-swe-' --output "$M/numa-swe-01"
"${N[@]}" python3 "$V/metal_report.py" "$M/numa-correct-01" "$M/numa-time-01" \
  --json "$M/numa-comparison.json" --markdown "$M/numa-comparison.md"
```

보고서는 기존 first/steady median/p90 표를 유지하고 N0별 VM stop, 내리기 ms/chunk, import mapping,
올리기, pf_fixed, CXL 사용량을 별도 NUMA 표로 낸다. 전체 관측 시간선도 JSON/Markdown에 남는다.
미측정 값은 공란이며 mock/파일 시험을 실제 VM 수치로 넣지 않는다.

## 31c: 도착 뒤 background promotion

`BG_PROMOTION_PLAN.md`의 고정 인터페이스를 사용한다. demotion은 DRAM → CXL,
promotion은 CXL → DRAM이다. 기존 `operation='promote'` 초기 CXL 배치는 실제로 demotion이다.
FC/KVM 변경은 별도 31a/31b를 병합해야 하며, 30e binary만으로 background 시험을 할 수 없다.

- `--bg-promote --node0-mib N --demote-before-hop`: 양쪽 FC에 `FC_BG_PROMOTE=1`,
  `FC_BG_PROMOTE_BATCH`(기본16), `FC_BG_PROMOTE_CPU`(lane base+5)를 전달한다.
  `--promote-node0`도 주어졌다면 background가 우선한다. 도착 뒤 멈춘 채 promotion은 하지 않는다.
- `--bg-promote-wait complete`가 기본이다. 완료 영수증을 받은 뒤 다음 hop으로 간다.
  `<ms>`는 수신 host의 Import resume 시각부터 센다. 시간이 지나도 끝나지 않았으면
  Pause로 promoter를 join하고 영수증과 pool을 검사한 뒤 resume하여 다음 demotion/hop으로 간다.
  중단 확인용 pause/resume의 controller 시간은 `bg_cancel_control_ns`다. API/guest 검증 지연 때문에
  실제 중단은 지정 시각보다 늦을 수 있으며 `end_mono_ns-start_mono_ns`가 실제 경과 시간이다.
- `--bg-promote-batch N`은 양수다. N0>0의 **모든** 실행은 background 옵션과 관계없이
  `FC_COPY_CPUS=base+2,...,base+6`을 전달한다. launch에서 상속된 네 env를 먼저 지운다.
- 정확성의 pool 보존 검사는 영수증 뒤에만 한다. 완료라면 homes0, 중단이라면
  `chunks-promoted`개의 homes를 기대한다. freeA/freeB/active homes의 정확한 분할을 기존 함수로 검사한다.
  Import 시점의 CXL capacity는 demotion 영수증을 사용한 논리적 도착 상태다. 비동기 작업 중 실제 순간 사용량은 아니다.

background는 `node0_bench`도 켠다. 멈춘 채 비교는 `--node0-bench --promote-node0`로 켠다.
runner가 memmap으로 node0의 낮은16MiB, heartbeat, 양쪽 확인 영역, dirty payload를 피한
가장 큰 연속 구간을 예약한다. 최대256MiB이며 작으면 줄인다(시간 case N0=256은188MiB,
N0=1024는256MiB). 너무 작은 node0에 안전한 구간이 없으면 부팅 전에 실패한다.
`lab_node0_bench_gpa/bytes` → init env → 실제 `/dev/mem` mmap으로 연결된다.

수신 agent는 Import API가 돌아오자마자 guest 명령으로 worker를 시작한다. worker는 별도 process로
vCPU1(1 vCPU이면0)에 pin하고 4KiB마다64-bit 읽기/쓰기를 반복한다. heartbeat dirty는 vCPU0에서 돈다.
`--node0-bench-passes`(기본0=횟수 제한 없음) 또는 `--node0-bench-ms`(기본10000ms) 중 먼저 닿으면 끝난다.
runner도 promotion 뒤100ms 관측 후 SIGTERM으로 정상 요약을 받는다. 멈춘 채 비교에는 promotion 전100ms의
node0 전부 CXL pass도 둔다. 중단 case에는 추가100ms를 기다리지 않는다.
pass는 guest CLOCK_MONOTONIC의 `NODE0_BENCH_JSON {"pass":i,"start_ns":..,"ns":..,"bytes":..}`,
끝에는 `{"summary":true,"passes":..,"start_ns":..,"end_ns":..,"ns":..,"bytes":..}`다.
serial 출력이 pass 속도를 제한하지 않게 `/ram/node0-bench.log`에 쓰고 수집 명령에서 serial로 내보낸다.

`EPT_BGPROMOTE_JSON`은 그대로 `transition.bg_promotion`, pass와 시계 기준은
`transition.receiver.node0_bench`에 보존한다. guest-ready 요청 전후 host monotonic과 ready의 guest 시각으로
변환 가능한 구간을 만들고 pass 전체가 속한 경우만 `during`/`after`/`all_cxl`로 분류한다.
경계/시계 불확실성은 `boundary`, 중단 후는 `after_cancel`이다. 서로 다른 host 시각을 빼지 않는다.
이 구간은 시계 offset이 관측 동안 안정적이라는 전제이며 guest clock pause/drift의 물리 검증은 남아 있다.
`pf_fixed`는 기존처럼 guest 확인까지이며 background mapping/fault도 함께 들어갈 수 있다.

| suite 선택 | case 수 | 실행 |
|---|---:|---|
| `^numa-bg-correct-` | 2 | N0=1GiB, dirty node0, hashes on, 25왕복, complete / 200ms cancel; lane queue 병렬 |
| `^numa-bg-time-` | 8 | N0=256/1024 × background/stopped × 반복1/2, adopt, hashes off, 25왕복; lane0 순차 |
| `^numa-bg-swe-` | 1 | 선택 Gin, N0=1GiB, 명령별 meminfo; 기존 numa-swe-n1024와 비교 |

정확성은 매 hop 두 확인 영역과 pool을 검사하고, 전체 `recopy_pages`가0이면 실패한다.
`metal_report.py`는 기존 표와 함께 completion/copy, 묶음 pause 중앙값/최대, recopy pages와 benchmark pass 표를 낸다.
Background 표의 pause 중앙값/최대는 case의 **모든 묶음**을 합친 값이다. completion은 중단까지의 시간도 포함한다.
벤치 표는 pass를 합친 중앙값/p90와 bytes, 시계 정렬 구간 폭을 표시한다.

initramfs 재포장은 기존 `metal_build.py --package`를 쓴다. `--reference-images`를 함께 주면
새 package의 raw 파일은 검증한 `--base-assets` raw에 대한 symlink라12GB 복사를 피한다.
이 package는 참조 경로가 유지되는 로컬 검증용이다. 배포용 합친 bundle은 기존 package 방식으로 만든다.
실제 root 실행 명령과 검증 범위는 `.codex-runs/31c.report.md`에 있다.
