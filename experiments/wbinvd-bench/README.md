# WBINVD 비용 측정 (2026-11-24)

`wbinvd_bench.ko` + 정적 링크 `wbinvd-bench`. CPU mask는 128 bit이며 **online인 NUMA 0 CPU만** 허용한다. 모듈 ioctl은 `CAP_SYS_RAWIO`, 장치 파일은 root 0600이 필요하다. 모듈 전체 측정은 mutex로 직렬화하고 CPU hotplug read lock을 잡는다. `concurrent`는 `on_each_cpu_mask(..., 1)`, `serial`은 CPU 번호 순서의 `smp_call_function_single(..., 1)`이다.

Codex는 빌드·anon/fake ioctl 확인·비root 복사만 했다. 아래 모듈 적재와 devdax 실행은 Claude가 root 권한으로 수행한다. DAX offset 0부터 지정한 범위의 매 64 B 첫 byte를 덮어쓰므로 **실험 전용 devdax**를 사용한다. VM, 다른 프로세스와 이 범위를 공유하지 않는다.

## Claude 실행: bud04

복사 위치: `/home/ijkim/agent-sandbox-cxl-metal/wbinvd-bench-20261124/`. 해당 디렉터리의 `SHA256SUMS`에는 실행 파일, 모듈, 소스, 문서, 빌드 증거가 들어 있다. bud04의 실행 커널도 `6.6.0-rc6-niagara-lreclaim-20260923`인지 확인한다.

다음 블록을 **root shell**에서 그대로 실행한다. `sudo`는 이 runbook에서 호출하지 않는다. 기본 sweep는 anon과 `/dev/dax62.0` 양쪽에서 실행한다. 장치가 다르면 `DAX`만 바꾼다. 쓰기 전 장치가 전용이며 1 GiB 이상인지 확인한다.

```bash
set -euo pipefail
cd /home/ijkim/agent-sandbox-cxl-metal/wbinvd-bench-20261124
sha256sum -c SHA256SUMS
test "$(uname -r)" = 6.6.0-rc6-niagara-lreclaim-20260923
modinfo -F vermagic ./wbinvd_bench.ko
unset WBINVD_BENCH_FAKE_IOCTL
DAX=/dev/dax62.0
test -c "$DAX"
out="results-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir "$out"
numactl --cpunodebind=0 --membind=0 insmod ./wbinvd_bench.ko
trap 'numactl --cpunodebind=0 --membind=0 rmmod wbinvd_bench' EXIT

# writer W=0; R=10. 매 반복에서 전체 S를 다시 더럽힌다.
for target in anon "$DAX"; do
  label=$(basename "$target")
  for size in 0 16 64 256 1024; do
    for mask in 0 0-3 0-15 0-31; do
      for mode in concurrent serial; do
        numactl --cpunodebind=0 --membind=0 ./wbinvd-bench \
          --target "$target" --size-mib "$size" --writer 0 \
          --mask "$mask" --mode "$mode" --repeats 10 \
          > "$out/$label-$size-$mask-$mode.jsonl"
      done
    done
    numactl --cpunodebind=0 --membind=0 ./wbinvd-bench \
      --target "$target" --size-mib "$size" --writer 0 \
      --mode clwb --repeats 10 > "$out/$label-$size-clwb.jsonl"
  done
done

# 다른 physical core CPU20에서 64 MiB를 계속 읽는다.
# mask 0-31에서는 CPU20도 WBINVD callback을 직접 실행한다.
# 나머지 mask에서는 CPU20이 callback 대상에서 빠진다.
for mask in 0 0-3 0-15 0-31; do
  for mode in concurrent serial; do
    numactl --cpunodebind=0 --membind=0 ./wbinvd-bench \
      --target "$DAX" --size-mib 256 --writer 0 \
      --mask "$mask" --mode "$mode" --repeats 20 --observer-cpu 20 \
      > "$out/observer-$mask-$mode.jsonl"
  done
done
numactl --cpunodebind=0 --membind=0 ./wbinvd-bench \
  --target "$DAX" --size-mib 256 --writer 0 --mode clwb \
  --repeats 20 --observer-cpu 20 > "$out/observer-clwb.jsonl"

numactl --cpunodebind=0 --membind=0 rmmod wbinvd_bench
trap - EXIT
echo "$out"
```

예상 시간: 위 전체 sweep는 약 2–10분, 보수적으로 15분을 잡는다. 이는 **실측 전 추정**이며 WBINVD의 실제 지연, 32 CPU serial 비용, 다른 작업에 따라 늘어난다. 90개의 기본 실행(900 flush)과 9개의 observer 실행(180 flush)이다. 먼저 `anon --size-mib 0 --mask 0 --repeats 3`으로 장치·ioctl이 정상인지 확인해도 된다. stdout을 파일로 저장하고 다른 측정과 동시에 돌리지 않는다.

## 출력과 해석

- `config`: target, size, writer, 실제 mask 배열, 방식, 반복 수, observer, fake 여부. 한 실행당 첫 줄이다.
- `sample`: `dirty_ns`(store + 사전 sfence), `flush_ns`(userspace에서 ioctl 또는 CLWB loop + sfence), `kernel_total_ns`(커널의 dispatch + 모든 callback 완료 대기), `cpu_ns`(각 CPU 안에서 `ktime_get_ns` → WBINVD → `ktime_get_ns`). 커널 시간은 validation/lock/copy를 제외한다. wall time은 `CLOCK_MONOTONIC_RAW`, kernel duration은 `ktime_get_ns`의 monotonic clock이다. 두 clock의 절대값을 비교하지 않는다.
- 기본 `--kernel-repeats 1`이다. 이 옵션을 늘리면 **커널 안에서는 다시 더럽히지 않고** WBINVD만 반복하며 `kernel_total_ns`와 `cpu_ns`는 합계가 된다. dirty-cache 실험에는 기본값을 유지한다.
- `observer_pass`: 64 MiB working set에서 64 B마다 volatile byte를 읽는 한 pass의 시작/끝/ns. 첫 3 pass는 warmup, 다음 8 pass의 산술 평균이 baseline이다. 이후 `baseline_ratio`는 `pass_ns / baseline_mean_ns`다. `flush_overlap`는 flush 구간을 둘러싼 atomic sequence로 잡은 보수적인 겹침 표시다. 정확한 겹침은 같은 clock인 pass와 sample의 시작/끝으로 판별한다. 최종 flush 뒤 최소 5 pass도 기록하므로 회복 비용을 볼 수 있다.
- observer가 돌아가는 동안 dirty 쓰기도 메모리/캐시 경합을 만든다. overlap pass와 non-overlap pass를 같이 보고, CLWB 비교군을 사용한다. baseline 대비 증가 전부를 WBINVD 하나의 효과로 해석하지 않는다. ratio는 같은 실행의 평균 baseline에 대한 값이며 독립 실험 간 오차막대를 대신하지 않는다.
- S=0은 이 도구가 target mapping/dirty를 생략한 기본 비용이다. 머신 전체 cache가 깨끗하다는 뜻은 아니다. CLWB S=0은 빈 loop와 sfence 비용이다.
- WBINVD의 cache domain은 CPU/플랫폼 구현에 달려 있다. 선택한 CPU에서 실행했다고 host의 모든 core/cache 또는 VM의 모든 줄이 비워졌다고 증명하지 못한다. SMT sibling·공유 LLC·다른 core의 복사본·VMM/host의 재접근·장치 내부 buffer를 구분해야 한다. mask는 writer를 포함하는 것이 기본이며, API는 포함 여부를 강제하지 않는다. VM 이동에서 수신 측 무효화를 생략할 수 있는지는 별도의 데이터 정합성 시험으로 검증해야 한다.
- `cpu_ns`는 cache domain을 공유하는 다른 callback과 상호 영향을 받을 수 있다. 전체 비용은 CPU별 합계와 다르다. serial/concurrent 차이는 dispatch/IPI와 shared-cache 효과도 포함한다. callback은 IRQ가 꺼진 상태에서 실행하므로 다른 core 영향 측정에서 대상에 CPU20이 포함됐는지 반드시 구분한다.

간단한 결과 요약(각 파일의 median flush 및 observer slowdown):

```bash
python3 - "$out" <<'PY'
import json, pathlib, statistics, sys
for path in sorted(pathlib.Path(sys.argv[1]).glob('*.jsonl')):
    rows = [json.loads(line) for line in path.open()]
    samples = [r for r in rows if r['type'] == 'sample']
    passes = [r for r in rows if r['type'] == 'observer_pass' and r['baseline_ratio'] is not None]
    overlap = [r['baseline_ratio'] for r in passes if any(
        r['start_ns'] < s['flush_end_ns'] and s['flush_start_ns'] < r['end_ns'] for s in samples)]
    print(path.name, 'median_flush_ms=', round(statistics.median(r['flush_ns'] for r in samples)/1e6, 4),
          'overlap_passes=', len(overlap),
          'overlap_median_ratio=', round(statistics.median(overlap), 3) if overlap else None,
          'overlap_max_ratio=', round(max(overlap), 3) if overlap else None)
PY
```

## 빌드와 비권한 dry-run: bud05

worktree 안에서 실행한다. 외부 build/source tree는 읽기만 한다. kbuild 외부 모듈 빌드이므로 결과 파일은 `M=` 아래에 생긴다. 아래 `find -newer`의 결과가 모두 비어 있어야 한다. 검증 완료된 빌드 기록은 `build-evidence.json`과 `.local/`에 있다.

```bash
cd /home/ijkim/agent-sandbox-cxl-wt/27a/experiments/wbinvd-bench
mkdir -p .local
touch .local/build-before.stamp
find /Serverless/Niagara-serverless/.work/kernel-l-page-build \
     /Serverless/Niagara-serverless/.work/kernel-l-page-source \
     -newer .local/build-before.stamp -print > .local/external-before.txt
numactl --cpunodebind=0 --membind=0 make
numactl --cpunodebind=0 --membind=0 make \
  -C /Serverless/Niagara-serverless/.work/kernel-l-page-build M="$PWD" modules
find /Serverless/Niagara-serverless/.work/kernel-l-page-build \
     /Serverless/Niagara-serverless/.work/kernel-l-page-source \
     -newer .local/build-before.stamp -print > .local/external-after.txt
test ! -s .local/external-before.txt
test ! -s .local/external-after.txt
modinfo ./wbinvd_bench.ko
file ./wbinvd-bench
numactl --cpunodebind=0 --membind=0 env WBINVD_BENCH_FAKE_IOCTL=1 \
  ./wbinvd-bench --target anon --size-mib 16 --mask 0-3 \
  --repeats 3 --observer-cpu 20 > .local/dry-run.jsonl
```

fake mode는 모듈 장치를 열지 않고 ioctl을 생략한다. target dirty와 observer는 실제 수행한다. `fake_ioctl:true`, 커널/CPU 시간 `null`로 표시하므로 이 결과를 WBINVD 성능 수치로 쓰면 안 된다. `clwb`는 fake 환경변수와 관계없이 실제 CLWB를 실행한다. NUMA1 CPU·offline CPU·빈 mask는 dry-run에서도 거절한다. 모듈 자체의 거절 경로는 적재 후 Claude가 확인할 항목이다.

bud04에 복사할 파일: `wbinvd_bench.ko`, `wbinvd-bench`, `README.md`, `Makefile`, `wbinvd_bench.h`, `wbinvd_bench.c`, `wbinvd-bench.c`, `build-evidence.json`, `SHA256SUMS`. 빌드 산출물은 git에 넣지 않고 소스와 작은 검증 증거만 로컬 커밋한다.
