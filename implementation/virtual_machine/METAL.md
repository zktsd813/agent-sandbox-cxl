# bud05 ↔ bud04 실행 runbook

24번은 **실행 준비만** 했다. 아래 root 명령, device mmap, KVM VM 생성과 실제 hop은 실행하지 않았다.
Claude가 사용자 승인을 받은 root shell에서 실행한다. 시간과 통과 기준은 아래와 같다.
실패하면 다음 단계로 가지 않는다. 장치/모듈 상태를 바꾸는 재시도도 승인 범위 안에서만 한다.

두 host는 같은 HPA를 쓴다. CFMWS는 `0x2880000000`, 128 GiB다.
Region1의 공유 할당은 그대로 쓴다. Region0, dax32, cxld, 다른 VM과 프로젝트는 건드리지 않는다.
새 tag나 메모리 할당, NFS, QEMU, 중첩 shadow sync, L1 제어기, L0 정답지를 사용하지 않는다.

## 파일과 배치

bud05 repo는 `/home/ijkim/agent-sandbox-cxl-latest`다. 준비 자료 식별자는 `20261123T1600Z`다.
실제 빌드·점검 시각은 로그/보고서에 있다. 이 디렉터리 이름을 측정 시각으로 해석하지 않는다.

- bud05: `implementation/virtual_machine/.local/metal/20261123T1600Z/`
- bud04 코드: `/home/ijkim/agent-sandbox-cxl-metal/code/`
- bud04 자산/모듈: `/home/ijkim/agent-sandbox-cxl-metal/bundle/`
- bud04 실행 자료: `/home/ijkim/agent-sandbox-cxl-metal/runs/<output 이름>/`
- 모듈의 정본: bud05 위 자료의 `modules/`, 각 bundle의 `modules/`. `SHA256SUMS` 참조.

예시 배치는 다음과 같다. CLI에는 장치/offset 기본값이 없다. 다른 배치는 겹침/범위 검사 후 사용한다.

| 내용 | 장치 | 장치 안 offset | 크기 | HPA |
|---|---|---:|---:|---:|
| RAM | dax62.0 | 0 | 2 GiB | `0x4780000000` |
| EPT | dax63.0 | 0 | 16 MiB | `0x4800000000` |
| 기존 mapper·쓰기 기록 | dax63.0 | 16 MiB | 64 MiB | `0x4801000000` |
| 플랫폼 probe 전용 | dax63.0 | 128 MiB | 최대 64 MiB | `0x4808000000` |

두 장치는 물리적으로 이어진 4 GiB window다. Mapper의 기존 offset 배열만 사용한다.
RAM이 장치 경계를 넘는 배치도 허용한다. EPT와 metadata는 각각 한 장치 안에 있어야 한다.
EPT의 16 MiB HPA 정렬, `device_dax`, align 4096, 단일 `dev_pagemap`과
`vmemmap_shift=0` 조건을 유지한다. 마지막 두 조건은 INIT ioctl이 실제 검사한다.
주소 보정은 없다. RAM과 EPT의 동일 HPA를 packet 수신 때 다시 사용한다.

아래 변수는 bud05에서 설정한다. root shell에도 그대로 설정한다.

```bash
cd /home/ijkim/agent-sandbox-cxl-latest
V=$PWD/implementation/virtual_machine
M=$V/.local/metal/20261123T1600Z
R=/home/ijkim/agent-sandbox-cxl-metal
N=(numactl --cpunodebind=0 --membind=0)
P=(--devices dax62.0 dax63.0 --ram-device dax62.0 --ram-offset 0
   --memory-mib 2048 --ept-device dax63.0 --ept-offset 0
   --metadata-device dax63.0 --metadata-offset 16777216)
"${N[@]}" python3 "$V/metal.py" plan "${P[@]}"
"${N[@]}" python3 "$V/metal.py" preflight "${P[@]}" --bundle "$M/bundle" --output "$M/preflight-before.json"
```

최초 nonroot preflight는 bud04의 kmem/2 MiB 정렬과 SMT 차이 때문에 실패해야 한다. hash 불일치나 메모리 부족은 따로 해결한다.
`inspect`는 `/dev/dax*`를 열지 않는다. uname -v, root=를 제외한 cmdline, microcode, node0 free,
외부 FC/QEMU, loadavg, 장치 driver/size/align, lsmod/refcount/holders/srcversion/build ID와 모든 자산 hash를 남긴다.
node0은 각 host 예산 8 GiB + 여유 4 GiB 이상이어야 한다. CPU 0–3은 node0의 서로 다른 물리 코어다.

## 먼저 해소할 현장 차이

2026-11-23 nonroot 확인에서 bud05의 `smt/active=1`, `smt/control=on`, cpu64 online=1이다.
bud04는 각각 0/off/0이다. 두 cmdline은 모두 nosmt다. **현재 preflight는 SMT 차이로도 거절한다.**
누가 SMT를 켰는지는 확인하지 않았다. 실행 중인 다른 세션의 CPU를 off하지 않는다.
사용자가 별도 유지보수 시간에 bud05를 nosmt 상태로 돌리기로 승인하고 관련 workload를 정리한 경우만
아래 root 명령을 실행할 수 있다. 자동 실행 절차에 포함하지 않는다. 이 조건을 해소하지 못하면 실제 시험을 보류한다.

```bash
# root, 선택적 host 유지보수: 목적=bud04와 SMT 상태 일치. 현재 Codex는 실행하지 않았다.
"${N[@]}" sh -c 'echo off > /sys/devices/system/cpu/smt/control'
"${N[@]}" sh -c 'cat /sys/devices/system/cpu/smt/active /sys/devices/system/cpu/smt/control'
# 되돌리기(원래 on으로): 같은 유지보수 조건에서 echo on > 위 control.
```

## 발견된 추가 차이: SMT

2026-11-23 점검에서 cmdline은 같았지만 **bud05 smt/active=1, control=on, CPU64 online=1**,
**bud04 active=0, control=off, CPU64 online=0**이었다. 양쪽 CPU0–3은 서로 다른 물리 코어다.
preflight는 SMT active 불일치도 거절한다. Codex는 이 상태를 바꾸지 않았다.
기존 세션의 프로세스/CPU 배치를 건드릴 수 있으므로 장치 준비와 별개로 운영자가 먼저 정리해야 한다.

운영자가 다른 세션에 영향 없는 유지보수 조건과 별도 승인을 확보했을 때만 bud05 root에서 가능한 명령이다.
목적은 두 host를 요청한 nosmt 조건으로 맞추는 것이다. 영향 없는 조건이 없으면 실행을 보류한다.

```bash
"${N[@]}" sh -c 'cat /sys/devices/system/cpu/smt/control /sys/devices/system/cpu/smt/active'
# 별도 유지보수 승인 뒤에만 실행. 다른 세션이 sibling CPU를 사용하면 하지 않는다.
"${N[@]}" sh -c 'echo off > /sys/devices/system/cpu/smt/control'
"${N[@]}" sh -c 'cat /sys/devices/system/cpu/smt/active /sys/devices/system/cpu/cpu64/online'
```

확인은 active=0, CPU64 offline 및 양쪽 preflight의 SMT 일치다.
되돌리기는 동일 root/NUMA0에서 `sh -c 'echo on > /sys/devices/system/cpu/smt/control'`이다.
이는 현재 bud05의 관찰 상태를 복구하는 명령이며 실험 후 자동으로 실행하지 않는다.

## 장치 준비 — Claude의 root 단계

소요 2–5분. 양쪽 root shell 자체와 모든 자식도 NUMA0에 둔다.
아래 bud04 절차는 DCD handler 재부착이라는 사용자 확인 사실에 근거한다.
실제 PCI BDF와 원래 driver를 먼저 기록한다. bud05의 cxl_pci는 재부착하지 않는다.

bud04 root shell:

```bash
R=/home/ijkim/agent-sandbox-cxl-metal
N=(numactl --cpunodebind=0 --membind=0)
"${N[@]}" sh -c 'readlink /sys/bus/pci/devices/0000:3d:00.0/driver; cat /proc/iomem' > "$R/before-device.txt"
"${N[@]}" fuser -v /dev/dax*.0
# bud04 PCI 재부착은 카드 전체에 영향을 준다. 모든 dax fd가 비고 region0 kmem도 전부 offline이어야 한다.
# 다른 세션이 하나라도 사용 중이면 재부착하지 않는다. 해당 프로세스를 종료하거나 메모리를 offline하지 않는다.
# fuser의 빈 결과(rc=1)만 허용한다. rc=0 또는 다른 오류면 중단한다.
# 목적: bud04 handler가 현재 공유 할당을 device_dax로 구성하게 한다.
"${N[@]}" sh -e -c 'echo 0000:3d:00.0 > /sys/bus/pci/drivers/cxl_pci/unbind
 echo 0000:3d:00.0 > /sys/bus/pci/drivers/cxl_pci/bind'
"${N[@]}" sh -c 'for d in dax62.0 dax63.0; do readlink /sys/bus/dax/devices/$d/driver; cat /sys/bus/dax/devices/$d/align; done'
```

확인: 공유 region1/tag가 유지되고 dax62/63이 device_dax여야 한다. handler가 변환하지 않았다면
그 이유를 확인한 뒤 다음의 **선택한 두 장치만** 변환한다. offline kmem임을 확인하지 못하면 실행하지 않는다.

```bash
# 목적: 선택된 offline kmem 두 장치를 devdax로 바꾼다. mode와 align은 별도 명령이다.
"${N[@]}" daxctl reconfigure-device --mode=devdax dax62.0 dax63.0
# 이미 device_dax이면 위 명령은 생략한다. align 변경은 필요할 때만 한다.
"${N[@]}" daxctl reconfigure-device --align=4096 dax62.0 dax63.0
```

되돌리기: PCI 재부착은 같은 unbind/bind로 원래 cxl_pci 연결을 복구한다. 원래 offline kmem 상태가 꼭 필요하면,
이 실험 프로세스가 모두 종료되고 `fuser`가 빈 뒤
`numactl --cpunodebind=0 --membind=0 daxctl reconfigure-device --mode=system-ram --no-online dax62.0 dax63.0`를 실행한다.
확인은 driver `kmem`, 해당 memory block 모두 offline이다. Region0이나 다른 dax는 바꾸지 않는다.
Align 변경의 복구는 장치가 사용되지 않을 때 `daxctl reconfigure-device --align=2097152 dax62.0 dax63.0`다.
복구도 root·NUMA0 명령이며 hotplug 후 online하지 않는다.

양쪽에서 root 증거를 만든다. `root-check`는 CEDT CFMWS, 각 resource, `/proc/iomem`, fuser를 읽어
예시 HPA/크기와 일치하고 System RAM 중첩·열린 fd가 없는지 거절 검사한다. 장치를 열거나 쓰지 않는다.
이 명령들은 읽기 전용이라 되돌리기가 없다. 결과의 `failures`가 빈 것이 통과 기준이다.

```bash
# bud05 root, 위 V/M/R/N/P 변수 사용
"${N[@]}" python3 "$V/metal.py" root-check "${P[@]}" --output "$M/root-A.json"
# bud04 root: 동일 P/N 변수를 설정하고 실행
"${N[@]}" python3 "$R/code/metal.py" root-check "${P[@]}" --output "$R/root-B.json"
```

## 플랫폼 확인 — KVM을 쓰지 않는다

소요 약 1분. 위 root 증거를 확인한 뒤, 선택한 장치의 probe 영역만 덮어쓴다.
되돌리기: 프로세스 종료로 mmap/fd가 닫힌다. probe 영역은 폐기 가능한 예약 영역이며 이전 내용은 복구하지 않는다.
다른 데이터가 있다면 실행하지 않는다.

bud05 root에서 SSH는 기존 ijkim 계정의 키를 쓰고, bud04 실행만 Claude가 승인받은 sudo로 root에 올린다.
Codex의 준비 과정에서는 이 승격 옵션을 사용하지 않았다.

```bash
H=(--peer bud04 --ssh-command 'runuser -u ijkim -- ssh' --remote-exec-prefix 'sudo -n')
"${N[@]}" python3 "$V/metal.py" probe --bundle "$M/bundle" "${H[@]}" \
  --probe-device /dev/dax63.0 --probe-offset 134217728 --probe-bytes 67108864 --output "$M/platform.json"
```

A의 초기 pattern writeback + B invalidate 뒤 17이어야 한다. A가 34를 쓰고 writeback하지 않은 상태의
B read, B만 invalidate한 read를 각각 기록한다. 마지막 A writeback + B invalidate 뒤 34·오류0이어야 한다.
중간 단계가 항상 옛 값이어야 한다고 가정하지 않는다. eviction이나 장치 동작에 따라 새 값도 가능하다.
중간 옛 값 관찰은 비일관성 증거다. 관찰하지 못했다면 비일관성 미확인으로 남긴다.
4 KiB–64 MiB의 clwb+sfence, clflushopt+mfence 시간/GB/s/실제 line 수, 순차 read/write와
dependent-load 및 store+clwb+sfence 지연도 기록한다. cache에 들어간 pointer chase는 CXL media 지연만을 뜻하지 않는다.

## 모듈 교체 — Claude의 root 단계

소요 각 host 1–2분. 모듈은 host 전체에 적용된다. 다른 세션의 VM을 종료하지 않는다.
VM 또는 예기치 않은 KVM holder가 있으면 교체를 중단한다. `rmmod -f`는 사용하지 않는다.

양쪽 root에서 각각 아래를 실행한다. bud05는 `D=$M/bundle/modules`, bud04는 `D=$R/bundle/modules`다.

```bash
"${N[@]}" lsmod
"${N[@]}" sh -c 'cat /sys/module/kvm_intel/refcnt; ls /sys/module/kvm/holders'
# 목적: stock 모듈을 안전하게 내리고 ABI/CRC가 맞는 세 모듈을 연결한다.
"${N[@]}" rmmod kvm_intel
"${N[@]}" rmmod kvm
"${N[@]}" insmod "$D/kvm.ko" nx_huge_pages=0 enable_pmu=0 dax_nested_root_sync=0
"${N[@]}" insmod "$D/kvm-intel.ko" nested=0 pml=1 enable_apicv=0 flexpriority=0 preemption_timer=0
"${N[@]}" insmod "$D/pool_memory_module.ko"
"${N[@]}" sh -c 'test -c /dev/cxl_pool; cat /sys/module/kvm/srcversion; cat /sys/module/kvm/parameters/dax_nested_root_sync'
"${N[@]}" dmesg --ctime | tail -40
```

확인: unknown symbol/version mismatch 경고가 없고 mapper가 존재해야 한다. KVM srcversion은 보고서의 최종값이다.
Intel 모듈은 stock과 srcversion이 같으므로 **build ID까지** preflight에서 비교한다.
두 module이 변경된 `kvm_host.h`를 함께 쓴다. kvm_amd나 다른 KVM 내부 ABI 소비자가 적재돼 있으면 중단한다.
비공개 core symbol 추가 export는 필요하지 않다. CONFIG_KVM_EPT_ADOPT는 빌드에 들어 있지만
VM의 INIT ioctl 전에는 `kvm->arch.ept_adopt == NULL`이고 일반 VM의 EPT/RUN은 stock 경로를 사용한다.
PFN write-fault 보완도 등록된 mapper VMA에만 적용한다. 위 PMU/NX/APICv/nested parameter 변경은 전역이므로
기존 host 설정 복구 시 원래 값으로 되돌린다.

복구: 이 실험 worker가 모두 종료된 뒤 각 host root에서
`numactl --cpunodebind=0 --membind=0 rmmod pool_memory_module`, 이어서 `rmmod kvm_intel`, `rmmod kvm`,
`modprobe kvm`, `modprobe kvm_intel`을 각각 NUMA0 prefix와 함께 실행한다.
확인은 원래 stock build ID/srcversion/refcount와 `/dev/kvm`이다. 모듈 파일 설치·depmod·재부팅은 하지 않는다.

## 실제 실행 순서

두 root-check 결과는 유효 기간 1시간이다. 오래되면 다시 만든다. bud05 root에서 합친다.

```bash
"${N[@]}" runuser -u ijkim -- ssh bud04 'numactl --cpunodebind=0 --membind=0 cat /home/ijkim/agent-sandbox-cxl-metal/root-B.json' > "$M/root-B.json"
"${N[@]}" python3 - "$M" <<'PY'
import json,pathlib,sys
p=pathlib.Path(sys.argv[1]);(p/'root.json').write_text(json.dumps({r:json.loads((p/('root-'+r+'.json')).read_text()) for r in ['A','B']},indent=2))
PY
C=(python3 "$V/metal.py" run "${P[@]}" --bundle "$M/bundle" "${H[@]}" --root-evidence "$M/root.json")
# 1. 짧은 smoke. 처음 부팅/promotion은 A만 한다. B의 DRAM seed는 수신 worker 준비에만 사용한다.
"${N[@]}" "${C[@]}" --workload dirty --vcpus 1 --iterations 1 --hashes --output "$M/smoke"
# 2. 200왕복 정확성, 각각 약 2–15분. --iterations는 왕복 횟수다.
"${N[@]}" "${C[@]}" --workload dirty --vcpus 1 --iterations 200 --hashes --output "$M/dirty-1"
"${N[@]}" "${C[@]}" --workload dirty --vcpus 2 --iterations 200 --hashes --output "$M/dirty-2"
"${N[@]}" "${C[@]}" --workload race --vcpus 2 --iterations 200 --hashes --output "$M/race-2"
# tier 비교. 동일한 API이며 export가 모든 DRAM chunk를 내린다.
"${N[@]}" "${C[@]}" --workload dirty --iterations 2 --hashes --tier-chunks 16 --tier-start 64 --tier-refault eager --tier-pre-demote --output "$M/tier-smoke"
# 3. 하나씩 오류 주입. 각 1분 이내. SWE에는 허용하지 않는다.
for fault in ram-invalidate ram-writeback ept-invalidate ept-writeback; do
  "${N[@]}" "${C[@]}" --workload dirty --iterations 2 --hashes --fail "$fault" --output "$M/fault-$fault"
  # 실패한 명령을 무시하고 다음 정상 실행으로 섞지 않는다. report/log를 먼저 판독한다.
done
# 4. 원본 SWE 3개. 각 1–5분. 원본 heavy indices와 명령 byte를 그대로 쓴다.
for name in gin-gonic__gin-3741 php-cs-fixer__php-cs-fixer-8331 micropython__micropython-13039; do
  "${N[@]}" "${C[@]}" --name "$name" --hashes --output "$M/swe-$name"
  "${N[@]}" python3 "$V/verify_swe_handoff.py" "$M/swe-$name/report.json"
done
# 5. 시간 비교: hash를 끈 ABAB. 각 block 200왕복. 약 5–20분.
for arm in A1 B1 A2 B2; do
  extra=(); case "$arm" in B*) extra=(--baseline);; esac
  "${N[@]}" "${C[@]}" --workload dirty --iterations 200 --measure "${extra[@]}" --output "$M/time-$arm"
done
```

통과 기준은 모든 정상 report `passed`, guest checksum/clock/TSC 오류0, 보낸 쪽 writeback 뒤 page hash와
받은 쪽 invalidate 뒤 hash 일치, release→adopt 전후 **사용된 EPT `[base,base+bump)`** hash 일치다.
할당되지 않은 EPT 뒷부분은 cache 정리 대상이 아니므로 비교하지 않는다. preclean 사이의 변경 집합도 누적한다.
hash는 정지 경계에서 기존 `page_hash`의 4 KiB XXH64를 실행한다. timing arm에서는 완전히 끈다.
기록 집합 자체의 누락에 대한 독립 L0 정답지는 없다. guest 검증과 host 양쪽 hash는 서로 보완한다.

오류 주입은 정확성 실패/정지 차단이 검출되면 성공적인 검출이다. 실제 오류가 안 보이면 “미검출”로 남긴다.
특히 EPT A/D 값, cache eviction 때문에 매번 값 오류가 나야 하는 것은 아니다.
실제 명령 지점의 `EPT_CACHE_JSON` 및 `NONCOHERENT_JSON` line 수로 생략이 적용됐는지 확인한다.
`--fail`은 RAM writeback, RAM invalidate, EPT writeback, EPT invalidate를 각각 생략한다.

SWE verifier는 원본 rc·시험 요약·제출물, 전체 serial 명령 순서·boot ID·삭제된 FD 연속성을 같은 검증기로 확인한다.
두 host의 block은 hash가 같은 로컬 파일이다. worker cwd의 `data.raw` symlink로 동일한 serialized disk_path를 유지하며
기존 read-only block 계약을 완화하지 않는다. 모든 vCPU thread는 2–3, 다른 VMM thread/controller는 0–1에 고정한다.

TCP는 hop마다 receiver를 띄우고 한 번 연결한다. 새 상주 daemon은 없다. packet은 기존 EptAdoptExport/Import 경로다.
ACK는 destination API가 resume를 완료한 뒤 보낸다. 합성 guest 검증 완료는 별도 serial receipt로 기다린다.
packet·wire·ACK byte 수, source/receiver 로컬 monotonic 시각과 wall 시각을 기록한다.
다른 host의 monotonic 값끼리 빼지 않는다. controller pause→검증 시간에는 SSH/serial 관찰 비용이 포함된다.
실패한 hop은 source를 재개하지 않는다. runner는 자신이 기록한 PID와 starttime이 일치한 worker만 종료하고 자료를 남긴다.

## 재빌드와 준비 시험

모든 빌드는 NUMA0, nice19, 공유 quiet.lock, 최대16 jobs로 한다. `metal_build.py`는 Niagara source/build를 읽기만 한다.
우리 cache의 DCD import `28ec385`로 오래된 KVM 수정들을 먼저 되돌리고 8개 base hash를 대조한 뒤 현재 patch를 적용한다.
현재 kernel의 core header(include/, arch/x86/include/)와 generated header/scripts/symvers를 private tree에 복사한다.
Niagara의 mm_struct 등 확장이 있으므로 DCD 원본의 core header로 host module을 만들면 안 된다. 원래 build tree에서 make를 실행하지 않는다.
아래 OUTPUT은 새 경로여야 한다.

```bash
"${N[@]}" nice -n 19 flock -s .codex-runs/quiet.lock python3 "$V/metal_build.py" --output "$M/rebuild-new"
CXL_LAB_FC_SOURCE="$M/fc" CXL_LAB_KERNEL_SOURCE="$M/host2/source" \
  "${N[@]}" nice -n 19 flock -s .codex-runs/quiet.lock bash "$V/build.sh" test
"${N[@]}" python3 "$V/metal.py" dry-run "${P[@]}" --bundle "$M/bundle" --output "$M/dry-repeat.json"
```

`build-evidence.json`과 `module-audit.json`에 vermagic/modinfo, 미해결 symbol0, CRC 비교를 남겼다.
`find /Serverless/Niagara-serverless/.work/kernel-l-page-build -newer <before.stamp>`는 비어 있었다.
모듈 적재, CEDT/resource/iomem/fuser root 판정, 실제 DAX INIT과 물리 hop은 이 runbook 실행 때 처음 검증한다.
