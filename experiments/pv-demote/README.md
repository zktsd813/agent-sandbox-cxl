# pvcopyd와 tier-ratio 연결

공통 설계는 `/home/ijkim/agent-sandbox-cxl-latest/.codex-runs/39-PLAN.md`다. `pvcp.h`는 그 문서의 little-endian 24-byte header, 24-byte entry, 48-byte response를 그대로 사용한다. 이 디렉터리는 host 복사 daemon과 연결 도구다. guest migration/page-table 처리는 39a kernel이 맡고, promotion은 guest NUMA balancing이 수행한다.

## 빌드와 장치 없는 시험

bud05의 일반 사용자로 실행한다. 모든 빌드·시험은 다음 제한을 상속한다. **host NUMA node 1은 사용하지 않는다.** 시험 guest의 node 1은 host node 0에 둔다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/39b
PV=$PWD/experiments/pv-demote
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C "$PV" static
nice -n 19 taskset -c 24-31 numactl --membind=0 make -C "$PV" check
```

`make static`은 `.local/pvcopyd`와 `.local/guest-copy`를 정적으로 빌드한다. `make`는 daemon의 일반 빌드도 지원한다. 생성물과 raw 로그는 `.local/`에만 둔다. Python은 표준 라이브러리만 쓴다.

`test-core.c`는 실제 daemon의 검증·NT copy·DSA completion 함수를 직접 호출한다. 가짜 completion의 parent/모든 leaf, partial/error/pending, 성공 시 `bytes_completed=0`, CC=0, sleep 80% 계산과 nanosleep을 확인한다. Python 시험은 wire 거절, 분할·연속 수신, 1024 entry, 복사 전 전체 batch 검증, GPA/file offset, `/proc/PID/fd`, shared/private VMA, VM별 map 분리와 종료 합계를 확인한다. DSA 장치는 열지 않는다.

## TCG 실제 연결

직접 vsock 시험에는 `CONFIG_VSOCKETS=y`, `CONFIG_VIRTIO_VSOCKETS=y`인 guest kernel이 필요하다. 39a 산출물의 현재 경로는 다음과 같다. 해당 세션의 최종 report에서 경로와 config를 다시 확인한다.

```bash
PV_KERNEL=/home/ijkim/agent-sandbox-cxl-wt/39a/.local/39a/build-turnend/arch/x86/boot/bzImage
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$PV/tcg-test.py" --kernel "$PV_KERNEL" --transport vsock \
  --out "$PV/.local/tcg-vsock-new"
nice -n 19 taskset -c 24-31 numactl --membind=0 \
  python3 "$PV/tcg-test.py" --kernel "$PV_KERNEL" --transport unix \
  --out "$PV/.local/tcg-unix-new"
```

출력 디렉터리는 새 경로여야 한다. 스크립트는 QEMU를 **`-accel tcg`만으로** 시작하고, 두 개의 256 MiB memfd backend를 `share=on,host-nodes=0,policy=bind,prealloc=on`으로 만든다. HMAT와 NUMA 구성은 tier-ratio 방식을 사용한다. `max-ram-below-4g=256M`으로 작은 VM에서도 PCI hole을 강제로 만들고 node 1 RAM을 4 GiB 위로 보낸다. QMP가 준비되고 `pvmap`과 daemon이 시작될 때까지 `-S`로 정지한다.

guest root 프로그램은 `mbind`로 src를 guest node 0, dst를 guest node 1에 할당하고 touch+mlock한다. `/proc/self/pagemap`의 PFN으로 GPA를 얻고, host CID 2 port 9407로 직접 요청한다. 응답 후 자기 주소의 내용을 세 번 대조한다. `/dev/mem`은 쓰지 않는다. serial의 `PVCP_OK` 세 줄, `PVCP_GUEST_EXIT=0`, daemon total `requests=3, bytes=12288, fallback=0`이 통과 기준이다.

이 host에서는 TCG의 `vhost-vsock-pci`와 AF_VSOCK 실제 요청 모두 성공했다. 기존 tier-ratio `build`/`build-turnend` config에는 `CONFIG_VSOCKETS`가 꺼져 있어, 39b는 별도 O= 디렉터리에 vsock을 켠 6.12.119 시험 kernel을 빌드해 사용했다(`.local/kernel/arch/x86/boot/bzImage`). 이는 39a migration 기능 검증용 kernel이 아니다. fallback 시험의 `--transport unix`는 guest의 raw virtio-serial stream을 host AF_UNIX listener로 연결한다. 같은 protocol·GPA 변환·복사·guest 내용 대조를 거친다.

## 실행과 map 생성

단일 VM의 고정 실행 형식:

```text
pvcopyd --listen vsock:9407 [--listen unix:PATH] --cid CID \
  --map GPA:LEN:PATH:OFFSET ... --engine dsa|cpu \
  [--wq /dev/dsa/wq0.0] [--wait sleep|spin] [--log FILE]
```

live QEMU를 `-S`, QMP socket, `share=on` memfd 두 개로 시작한 뒤 다음처럼 map 인자를 얻는다. PID는 wrapper의 PID가 아니라 QEMU 자체 PID다.

```bash
python3 "$PV/pvmap.py" --qmp /absolute/run/pv.qmp --pid "$QEMU_PID" --json > /absolute/run/map-argv.json
mapfile -t pv_maps < <(python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))))' /absolute/run/map-argv.json)
nice -n 19 taskset -c 30 numactl --membind=0 "$PV/.local/pvcopyd" \
  --listen vsock:9407 --cid 1939 "${pv_maps[@]}" --engine cpu \
  --log /absolute/run/pvcopyd.jsonl
```

daemon은 foreground로 실행한다. 다른 terminal에서 준비 메시지를 확인하고 QMP `cont`를 보낸다. tier-ratio 패치는 이 순서를 자동으로 처리한다. `pvmap.py`의 기본 출력은 shell-quoted `--map` 인자이고, 프로그램에서 실행할 때는 위의 `--json` argv 형식을 권한다.

`pvmap.py`는 QMP vCPU thread ID로 socket과 PID가 같은 QEMU인지 확인하고, `qom-get /objects/ID share`가 true인지 검사한다. `info mtree -f`의 system-memory FlatView만 읽어 RAM의 GPA/길이/backend offset을 얻는다. `info ramblock`의 HVA → `/proc/PID/maps`의 device/inode → `/proc/PID/fd` 순으로 backend를 찾는다. **이름·크기·fd 순서로 추측하지 않는다.** 두 memfd의 이름과 크기가 같아도 구분한다. ROM/PCI hole은 등록하지 않으며 알 수 없는 RAM/분할 VMA/정렬되지 않은 범위는 거절한다. QEMU 8.2.2 실제 출력으로 검증했다.

daemon은 각 범위를 `MAP_SHARED|MAP_POPULATE`로 연다. `/proc/<pid>/fd/<n>` 인자는 그 inode/offset 범위가 원래 프로세스에서 writable shared VMA인지도 시작할 때 검사한다. 따라서 QMP 검사 없이 수동으로 넣은 `share=off` QEMU map도 거절한다. 일반 파일은 같은 mmap 방식을 쓴다. map은 신뢰하는 관리자가 제공해야 하고, QEMU 재시작·memory hotplug 뒤에는 다시 생성해야 한다.

여러 VM은 **하나의 daemon**에 다음처럼 등록한다. AF_VSOCK은 peer CID로 map을 선택하며 등록하지 않은 CID는 즉시 끊는다. CID는 3..4294967294의 live VM별 고유 값이다. host CID 2는 guest CID로 쓰지 않는다. 각 UNIX listener는 직전 `--vm`에 속한다.

```text
pvcopyd --listen vsock:9407 --engine cpu \
  --vm 1939 --map ... --listen unix:/run/user/1001/pv-1939.sock \
  --vm 1940 --map ... --listen unix:/run/user/1001/pv-1940.sock
```

연결은 nonblocking poll로 받고, 복사는 daemon의 **한 thread**에서 순차 실행한다. 한 VM의 persistent stream 요청은 순서대로 처리한다. 다른 VM도 같은 copy thread를 공유하므로 동시 DSA 제출은 없다. UNIX socket은 0600이며 기존 socket을 덮어쓰지 않는다. private run directory를 사용한다.

magic/version/op/flags/n, 4 KiB 정렬, 4 KiB..2 MiB 길이, 범위·overflow를 검사한다. 한 entry는 단일 map 안에 들어가야 한다. 같은 batch의 모든 src와 모든 dst가 서로 겹치지 않아야 하고, dst끼리의 겹침도 거절한다(src끼리의 겹침은 허용). map의 GPA나 같은 backing의 offset alias도 거절한다. 검증을 마치기 전에는 복사하지 않는다. 잘못된 header는 status 1을 보낸 뒤 연결을 닫고, entry 거절은 status 1 뒤 같은 연결을 계속 받는다.

## DSA engine과 측정 의미

31e `dsa-bench.c`의 64-byte descriptor, cache-line별 completion, dedicated user WQ의 MOVDIR64B 제출 방식을 사용한다. 기본 queue는 운영자가 설정한 **`/dev/dsa/wq0.0`**, dsa0 group 0, 최대 batch 1024, 최대 transfer 2 MiB 이상이다. daemon은 NUMA 0, SVA/PASID, enabled/dedicated/user 및 비어 있는 WQ를 read-only sysfs로 확인한다. setup/reset은 수행하지 않는다.

각 요청은 batch memmove이며 CC=0, BOF=0이다. entry가 하나면 NOOP 하나를 더해 batch 최소 길이 2를 만족한다. parent 성공·`descs_completed`와 모든 leaf 성공을 확인한다. 성공한 memmove의 `bytes_completed`는 **0**이어야 한다.

기본 `--wait sleep`은 `bytes / bandwidth` 예상 시간의 80%를 nanosleep하고 이후 50 µs마다 확인한다. `--bandwidth` 기본은 3.7 GiB/s(3972844748 B/s), `--timeout-ms` 기본은 30000이다. 이는 초깃값이며 DSA 측정에서 조정한다. `--wait spin`은 같은 completion 검사를 busy wait로 수행하는 비교 조건이다.

오류·partial·timeout 시 **dedicated WQ fd close가 drain을 끝낸 뒤** portal을 unmap하고 전체 batch를 CPU NT copy+sfence로 다시 복사한다. source가 어느 dst와도 겹치지 않아야 하는 이유다. 응답은 status 0, engine=0, fallback=1이다. WQ가 처음부터 열리지 않아도 CPU로 끝낸다. 실패 후 같은 daemon에서는 DSA를 다시 열지 않고 계속 fallback한다. 복구하려면 operator가 원인을 해결하고 daemon을 다시 시작한다. in-flight work가 있는 daemon을 강제로 죽이거나 dsa0을 reset하지 않는다.

요청 JSON의 `engine`은 실제 완료 engine 문자열이고 응답은 0=CPU/1=DSA다. `cpu_ns`는 요청의 검증·제출·대기·복사 구간에서 `CLOCK_THREAD_CPUTIME_ID`로 잰 값이다. `wall_ns`는 같은 구간의 `CLOCK_MONOTONIC`, `wait_ns`는 DSA 제출부터 completion 또는 drain까지의 wall이다. socket 수신/응답·JSON 기록·시작 시 mmap 비용은 이 요청 구간에 포함하지 않는다. idle 시간도 합계 CPU에 더하지 않는다. SIGTERM/SIGINT는 진행 중 복사와 drain을 마친 뒤 `kind=total` 합계를 한 줄 남기고 종료한다.

## tier-ratio에 적용할 패치

**39b는 tier-ratio 원본을 수정하지 않았다.** `tier-ratio.patch`는 다음 세 파일에 적용하는 제안이다: `tier.py`, `tier-init2.sh`, `trx2.c`. 기준 파일의 SHA256은 report에 있다. tier-ratio 소유 세션에서 적용하고 helper를 다시 빌드한다.

```bash
cd /home/ijkim/agent-sandbox-cxl-latest
git apply --check /home/ijkim/agent-sandbox-cxl-wt/39b/experiments/pv-demote/tier-ratio.patch
git apply /home/ijkim/agent-sandbox-cxl-wt/39b/experiments/pv-demote/tier-ratio.patch
nice -n 19 taskset -c 24-31 numactl --membind=0 gcc -O2 -static -Wall -Wextra \
  -o experiments/tier-ratio/.local/bin/trx2 experiments/tier-ratio/trx2.c
```

패치는 QEMU memfd에 `share=on`을 명시하고, A–D에서 QMP와 `-S`, C/D에서 `vhost-vsock-pci,guest-cid=N`을 추가한다. daemon의 map/명령/stderr/JSON을 run 디렉터리에 저장하고 guest를 재개한다. run 종료 시 daemon을 SIGTERM하고 합계가 나올 때까지 기다린다. 기존 tier-ratio 실측용 KVM 명령과 stock-module/lock 검사는 유지된다. **39b에서는 이 KVM 경로를 실행하지 않았다.** 위 TCG 스크립트가 39b의 실제 연결 시험이다.

| 조건 | guest 설정 | step 끝 | 복사 |
|---|---|---|---|
| A | numa_balancing=2, pv_copy=0 | 추가 demotion 없음 | 기존 guest 경로 |
| B | numa_balancing=2, pv_copy=0 | demote_all 0 1 | guest CPU |
| C | numa_balancing=2, pv_copy=1 | demote_all 0 1 | host DSA |
| D | numa_balancing=2, pv_copy=1 | demote_all 0 1 | host CPU |

각 조건은 `--drop-clean 0|1`로 이름을 구분한다(`n0-Nm-nb2-C-drop1` 등). B/C/D의 drop1은 `demote_all`에 `0 1 1`을 쓴다. A-drop1은 추가 demotion 자체가 없으므로 A-drop0과 같은 동작인 대조군이다. 이 패치의 step은 기존 harness의 command 한 개다. demotion 시간을 다음 LLM gap에서 빼는 기존 turn-end 정책을 따른다. 마지막 command 뒤의 demotion도 수집한다. `--turnend`와 병용하지 않는다.

다음 명령은 **tier-ratio 소유 세션이 KVM 실측 시** 실행한다. NAME과 VM_MIB/N0_MIB는 기존 trace와 node-0 크기 격자를 그대로 대입한다. 모든 조건에서 같은 39a kernel을 사용한다. A/B/D는 기존 harness의 lock 획득을 사용한다.

```bash
cd /home/ijkim/agent-sandbox-cxl-latest
PV=/home/ijkim/agent-sandbox-cxl-wt/39b/experiments/pv-demote
PV_KERNEL=/home/ijkim/agent-sandbox-cxl-wt/39a/.local/39a/build-turnend/arch/x86/boot/bzImage
for condition in A B D; do
  for drop in 0 1; do
    nice -n 19 taskset -c 24-31 numactl --membind=0 python3 experiments/tier-ratio/tier.py run "$NAME" \
      --vm-mib "$VM_MIB" --node0-mib "$N0_MIB" --kernel "$PV_KERNEL" \
      --vcpu-cpus 24-27 --vmm-cpus 28-29 --pv-cpus 30 --pv-dir "$PV" \
      --pv-condition "$condition" --drop-clean "$drop" --guest-cid 1939
  done
done
```

C는 아래 root lock 절차가 먼저다. root operator가 **두 lock을 계속 보유하는 동안에만** 사용자 terminal에서 `--no-lock`으로 실행한다. harness에서 다시 lock을 잡으면 root와 교착한다.

```bash
nice -n 19 taskset -c 24-31 numactl --membind=0 python3 experiments/tier-ratio/tier.py run "$NAME" \
  --vm-mib "$VM_MIB" --node0-mib "$N0_MIB" --kernel "$PV_KERNEL" \
  --vcpu-cpus 24-27 --vmm-cpus 28-29 --pv-cpus 30 --pv-dir "$PV" \
  --pv-condition C --drop-clean 0 --guest-cid 1939 --pv-wq /dev/dsa/wq0.0 --no-lock
```

같은 조건을 `--drop-clean 1`로 반복한다. spin 비교는 `--pv-wait spin`을 추가하고 별도 `--out` 경로를 사용한다. 자동 condition 이름에는 wait 방식이 포함되지 않으므로 sleep 결과를 덮어쓰지 않게 한다. 총 RAM과 node-0 크기, node1-dram 여부, 반복 횟수, trace·kernel hash를 맞춘다.

## root operator의 DSA lock 인계

31e의 `configure.py`는 dsa0 전체를 setup/reset하므로 WQ만 다르게 골라도 다른 세션과 공존시킬 수 없다. **Claude의 넘기기 실측도 같은 dsa0을 setup/reset한다.** 다음 구간 전체를 같은 `lab.lock` → `quiet.lock`의 exclusive lock 안에 둔다:

`setup → C 실측 → daemon 종료·drain 확인 → reset → lock 해제`.

root operator terminal에서 실행할 절차다(39b 일반 사용자 세션에서는 실행하지 않았다).

```bash
LOCKS=/home/ijkim/agent-sandbox-cxl-latest/.codex-runs
CONFIG=/home/ijkim/agent-sandbox-cxl-wt/31e/experiments/dsa-bench/configure.py
DSA_STATE=/home/ijkim/agent-sandbox-cxl-wt/39b/experiments/pv-demote/.local/dsa0-state.json
exec 9>"$LOCKS/lab.lock"
flock -x 9
exec 8>"$LOCKS/quiet.lock"
flock -x 8
python3 "$CONFIG" setup --wqs 1 --engines 4 --state-file "$DSA_STATE"
# 두 lock을 유지한다. 사용자 terminal에서 위 C --no-lock 실측을 실행한다.
# 모든 pvcopyd가 정상 종료하고 WQ clients=0인지 확인한 뒤에만:
cat /sys/bus/dsa/devices/wq0.0/clients
python3 "$CONFIG" reset --state-file "$DSA_STATE"
flock -u 8
flock -u 9
```

Claude 또는 다른 root operator가 lock을 보유하면 기다린다. setup/reset만 짧게 lock 안에서 하고 실측 중 풀면 안 된다. reset 실패 시 snapshot을 보존하고 lock도 유지해 원인을 해결한다. guest/daemon이 살아 있는 상태에서 다른 세션에 넘기지 않는다. DSA 비교에는 stock KVM 확인도 기존 tier-ratio 규칙대로 필요하다.

## 결과 확인과 제한

- `result.json.demotions`: step별 원래 `demote_all` 11개 값 + guest wall + node0 free/used KiB. `kernel_ns`, `migrated/failed/dropped`, `pv_requests/pv_bytes/pv_host_*`, `fallback_pages`를 비교한다. raw 줄은 `out/demotions.tsv`에 남는다.
- `result.json.pvcopyd`: daemon total. `cpu_ns`, `wall_ns`, `wait_ns`, bytes, fallback, rejected/errors를 확인한다. `out/pv-stats*.txt` 및 `result.json.pv_stats`와 요청/bytes를 대조한다. C/D의 `pv_valid`는 작업이 있고 guest/host 요청·bytes가 같으며 fallback/거절/오류가 없고 run이 완료된 경우에만 true다. C에서 CPU fallback이 발생한 run은 DSA 실측으로 쓰지 않는다.
- `node0_used_kib`는 step demotion 후 node-0 총량−free다. 옮기지 못한 folio 외 kernel 메모리도 포함하므로 `failed`와 구분해 해석한다. 다음 command의 `commands[].vmstat.pgpromote_success`, `numa_hint_faults`와 무거운 command tax를 함께 본다.
- `share=on`은 필수다. share=off는 guest가 쓴 내용이 daemon memfd view에 보이지 않는다. map은 VM 재시작 때마다 새로 만들며 pid/fd를 재사용하지 않는다.
- CID는 동시에 살아 있는 VM 전체에서 고유해야 한다. host port 9407에는 daemon 하나를 두고 여러 VM은 `--vm`으로 합친다. 39a/다른 시험의 daemon과 같은 port를 동시에 bind하지 않는다.
- Linux 6.12의 `CONFIG_VSOCKETS`, `CONFIG_VIRTIO_VSOCKETS`, `NUMA_BALANCING`, `ACPI_HMAT`, `MIGRATION`, `IDLE_PAGE_TRACKING` 등을 확인한다. `demote_all` 및 `pv_copy` sysfs가 없으면 B–D는 실패 처리한다. reasons는 39a의 MR_DEMOTION 기본값을 유지·기록한다(6.12.119에서는 bit 8, 0x100). 기존 6.6 kernel은 tiering 비교에 쓰지 않는다.
- 실제 DSA 오류·timeout의 하드웨어 drain과 성능, KVM 실측, 39a kernel의 demote_all과 연결한 전체 workload 측정은 담당 세션에서 이어서 검증한다. 이 작업의 통과 범위는 장치 없는 시험과 TCG user-program 연결이다.
