# Motivation 실험 공통 설정. 각 실행 스크립트가 source한다.
# 실측은 RUN=1일 때만 한다. 기본은 --describe(root, 잠금, 장치를 건드리지 않고 실행 계획만 검사).
# 잠금(lab.lock, quiet.lock)은 scripts/root-lab.sh가 두 서버 모두에서 잡는다. NUMA 0(CPU 0-31)만 쓴다.
MOT_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# 12-02 정리 뒤 bundle과 template(bud04에도 같은 경로로 복사돼 있다).
export E2_BUILD_ROOT=${E2_BUILD_ROOT:-$HOME/agent-sandbox-cxl-builds/merge67}
source "$MOT_REPO/scripts/paths.sh"
export E2_REPO=$MOT_REPO
# 생성한 trace, payload, 분석 출력.
MOT_STORE=${MOT_STORE:-$E2_STORE/motivation}
# trace 생성기 공통 입력(traces/README.md와 같다).
CAL=(--fixed78 "$E2_INPUTS/manifests/fixed78.json" --azure "$E2_INPUTS/traces/azure-copilot"
     --width-run "$E2_INPUTS/traces/calibration/width"
     --width-manifest "$E2_INPUTS/traces/calibration/width/manifest.json")
# 명령별 실행 시간과 CPU 시간의 출처: 12-01 DRAM-only 실행(서버마다 한 부분).
EXEC_RUNS=$E2_STORE/reference-runs/wi-20261201/A,$E2_STORE/reference-runs/wi-20261201/B

mot_missing() {  # 구현이 빠진 조건은 실행하지 않고 이유를 적는다.
    echo "구현 필요: $*" >&2
    return 3
}

# fleet 실행 한 번. 12-01 DRAM-only 기준 실행(wi-20261201)과 같은 harness 옵션에서 출발한다.
#   mot_run one|two LABEL MANIFEST [harness 옵션...]
# one = bud05 한 대, two = bud05(A) + bud04(B). --duration, --memory, --boundary 등은 호출자가 준다.
mot_run() {
    local hosts=$1 label=$2 manifest=$3; shift 3
    local bundle=${E2_BUNDLE:-$E2_BUILD_ROOT/bundle} L=$E2_BUILD_ROOT/physical
    local batch=${MOT_BATCH:-$(date -u +%Y%m%dT%H%M%SZ)} vms rc=0
    local T=${E2_TEMPLATES:-"$E2_BUILD_ROOT/templates/$(cat "$bundle/template-release")"}
    vms=$(python3 -B -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["vms"]))' "$manifest")
    local -a where=(--one-host)
    [[ $hosts == two ]] && where=()
    local -a launch=(env E2_DROP_CACHES=1 FC_E2_FULL_INVALIDATE=0 FC_E2_SYNC_RETIRE=0
        E2_BUILD_ROOT="$E2_BUILD_ROOT" E2_HOST_NODE=0 E2_CPUS=0-31 E2_LANE_BASE=0x3880000000 E2_SCRUB_ENGINE=dsa
        E2_BUNDLE="$bundle" E2_PEER_BUNDLE="${E2_PEER_BUNDLE:-$bundle}" E2_PEER_RUNS_ROOT="$E2_PEER_RUNS_ROOT"
        E2_RUNS_ROOT="$L/$batch/$label"
        bash scripts/root-run.sh two-host "${where[@]}" --vms "$vms" --sessions steady --start restore
        --templates "$T" --receiver lazy --boot-jobs 1 --warm-pool 0 --method 1 --policy static
        --guest-memlog 5 --guest-hmat on --host-cores 32 --allow-diverged --keep-going --idle-seconds 0
        --command-timeout 240 --trace "$manifest" "$@")
    if [[ ${RUN:-0} != 1 ]]; then
        (cd "$MOT_REPO" && "${launch[@]}" --describe)
        return
    fi
    mkdir -p "$L"
    printf '== START %s %s\n' "$label" "$(date -u +%T)" >> "$L/queue.log"
    (cd "$MOT_REPO" && sudo -n "${launch[@]}" > "$L/$label.log" 2>&1) || rc=$?
    printf '== END %s rc=%s %s %s\n' "$label" "$rc" "$(date -u +%T)" \
        "$(grep -m1 -o 'results /[^ ]*' "$L/$label.log" || true)" >> "$L/queue.log"
    return "$rc"
}
