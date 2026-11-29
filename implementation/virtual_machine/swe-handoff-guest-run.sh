#!/bin/sh
# Immutable /lower deliberately excludes trace edits in the overlay upperdir.
# Bound content reads to tool binaries plus <=64 small module/repo files each.
disk_prepare() {
    D=/ram/disk-proof
    mkdir -p "$D"
    : > "$D/roots"
    for path in usr/local/go/bin usr/local/go/pkg/tool/linux_amd64 usr/local/go/src/runtime root/go/pkg/mod root/.cache/go-build testbed; do
        [ ! -d "/lower/$path" ] || echo "/lower/$path" >> "$D/roots"
    done
    : > "$D/files"
    for path in usr/local/go/VERSION usr/local/go/go.env usr/local/go/bin/go usr/local/go/pkg/tool/linux_amd64/compile usr/local/go/src/runtime/runtime2.go root/.cache/go-build/21/215a238c260a16d850bdcce194bc78c4e8fb58df8b1a2751eb9b651d35b5514b-a testbed/go.mod testbed/go.sum; do
        [ ! -f "/lower/$path" ] || echo "/lower/$path" >> "$D/files"
    done
    for path in root/go/pkg/mod root/.cache/go-build testbed; do
        if [ -d "/lower/$path" ]; then
            find "/lower/$path" -type f -size -1025k | LC_ALL=C sort | head -n 64 >> "$D/files"
        fi
    done
    if [ ! -s "$D/files" ]; then
        # Terminal-Bench images have different working directories and shells.
        echo /lower/etc >> "$D/roots"
        find /lower/etc -type f -size -1025k | LC_ALL=C sort | head -n 64 > "$D/files"
    fi
    LC_ALL=C sort -u "$D/files" > "$D/files.sorted"
    mv "$D/files.sorted" "$D/files"
    cp "$D/files" "$R/disk-files.txt"; cp "$D/roots" "$R/disk-roots.txt"
}
disk_snapshot() {
    output=$1
    : > "$output.sha256"; : > "$output.metadata"
    # Reading each name separately preserves whitespace and propagates failures.
    while IFS= read -r path; do
        sha256sum "$path" >> "$output.sha256" || return 1
    done < "$D/files"
    while IFS= read -r path; do
        LC_ALL=C ls -lnR "$path" >> "$output.metadata" || return 1
    done < "$D/roots"
}
ext4_count() { dmesg | awk '/EXT4-fs (error|warning)/ {n++} END {print n+0}'; }
disk_check() {
    D=/ram/disk-proof
    [ "$EXTRA" != baseline ] || disk_prepare
    equal=false; retry_equal=null; first_ok=true; retry_ok=null
    before=$(ext4_count)
    disk_snapshot "$R/disk-$TOKEN-first" || first_ok=false
    content=$(sha256sum "$R/disk-$TOKEN-first.sha256"); content=${content%% *}
    metadata=$(sha256sum "$R/disk-$TOKEN-first.metadata"); metadata=${metadata%% *}
    actual=$content:$metadata
    if [ "$EXTRA" = baseline ]; then expected=$actual; else expected=$EXTRA; fi
    if [ "$actual" = "$expected" ] && [ "$first_ok" = true ]; then equal=true; fi
    retry_content=none; retry_metadata=none
    if [ "$equal" = false ]; then
        echo 3 > /proc/sys/vm/drop_caches
        retry_ok=true
        disk_snapshot "$R/disk-$TOKEN-retry" || retry_ok=false
        retry_content=$(sha256sum "$R/disk-$TOKEN-retry.sha256"); retry_content=${retry_content%% *}
        retry_metadata=$(sha256sum "$R/disk-$TOKEN-retry.metadata"); retry_metadata=${retry_metadata%% *}
        retry_equal=false
        if [ "$retry_content:$retry_metadata" = "$expected" ] && [ "$retry_ok" = true ]; then retry_equal=true; fi
    fi
    after=$(ext4_count)
    printf '{"event":"trace_disk_check","label":"%s","content_sha256":"%s","metadata_sha256":"%s","equal":%s,"first_ok":%s,"retry_equal":%s,"retry_ok":%s,"retry_content_sha256":"%s","retry_metadata_sha256":"%s","ext4_before":%s,"ext4_errors":%s,"files":%s}\n' "$TOKEN" "$content" "$metadata" "$equal" "$first_ok" "$retry_equal" "$retry_ok" "$retry_content" "$retry_metadata" "$before" "$after" "$(wc -l < "$D/files")"
}

# The E2 initramfs uses the same on-disk evidence and retry rules.
if [ "${FC_DISK_FUNCTIONS_ONLY:-0}" = 1 ]; then return 0; fi

# A sequential command protocol. Raw workload output never enters the serial protocol.
set -eu
trap 'echo TRACE_FATAL_controller' EXIT
export PATH=/bin:/lab
B=/bin/busybox
T=/newroot/trace
R=$T/results
mkdir -p "$R"
read COUNT TIMEOUT < "$T/meta"
BOOT=$(cat /proc/sys/kernel/random/boot_id)
NEXT=0
FD_ORDINAL=0
printf '%s 0\n' "$BOOT" > "$T/state"
i=0
while [ "$i" -lt 4096 ]; do printf 'FD-%s-%s\n' "$BOOT" "$i"; i=$((i + 1)); done > "$T/fd-sentinel"
exec 9<"$T/fd-sentinel"
rm "$T/fd-sentinel"
printf '{"event":"trace_ready","boot_id":"%s","pid":%s,"command_count":%s}\n' "$BOOT" "$$" "$COUNT"

RUNNING=0
# USER_HZ is 100 in this Linux guest. Keep raw per-CPU counters in the archive.
cpu_stat() { awk '/^cpu[0-9]+ / {print}' /proc/stat; }
# Wait for each original command and preserve its actual return code.
finish_command() {
    RC=0
    wait "$COMMAND_PID" || RC=$?
    kill -KILL "-$WATCHDOG_PID" "$WATCHDOG_PID" 2>/dev/null || true
    wait "$WATCHDOG_PID" 2>/dev/null || true
    # A command that leaves children running is not allowed to contaminate the next command.
    kill -KILL "-$COMMAND_PID" 2>/dev/null || true
    read END _ < /proc/uptime
    cat /sys/class/block/vda/stat > "$R/$N.block-after"
    cpu_stat > "$R/$N.cpu-after"
    OUT_SHA=$(sha256sum "$R/$N.out"); OUT_SHA=${OUT_SHA%% *}
    NEXT=$((NEXT + 1))
    printf '%s %s %s\n' "$BOOT" "$NEXT" "$OUT_SHA" > "$T/state"
    TIMED_OUT=false; [ ! -e "$R/$N.timeout" ] || TIMED_OUT=true
    END_EVENT=trace_end
    printf '{"event":"%s","label":"%s","run_label":"%s","index":%s,"command_sha256":"%s","rc":%s,"start_s":%s,"end_s":%s,"output_sha256":"%s","next_index":%s,"timed_out":%s}\n' "$END_EVENT" "$TOKEN" "$RUN_TOKEN" "$INDEX" "$CMD_SHA" "$RC" "$START" "$END" "$OUT_SHA" "$NEXT" "$TIMED_OUT" > "$R/$N.json"
    cat "$R/$N.json"
    if [ "$NEXT" -eq "$COUNT" ]; then printf '{"completed_commands":%s}\n' "$COUNT" > "$R/complete.json"; fi
    RUNNING=0
}

while read -r OP ARG TOKEN EXTRA; do
    case "$OP" in
        run) INDEX=$ARG ;;
        *) EXTRA=$TOKEN; TOKEN=$ARG ;;
    esac
    case "$TOKEN" in ''|*[!a-zA-Z0-9_-]*) echo '{"event":"trace_protocol_error"}'; continue ;; esac
    case "$OP" in
        disk_check)
            disk_check
            ;;
        heartbeat)
            case "$EXTRA" in
                *@*) export LAB_HEARTBEAT_POLL_US=${EXTRA##*@}; EXTRA=${EXTRA%@*} ;;
                *) unset LAB_HEARTBEAT_POLL_US ;;
            esac
            VCPUS=$(awk '/^cpu[0-9]+ / {n++} END {print n}' /proc/stat)
            MODE=1; SLEEP=0
            if [ "$EXTRA" = idle ]; then MODE=0; VCPUS=1; SLEEP=2; fi
            unset LAB_HEARTBEAT_RACE_PAGES LAB_HEARTBEAT_DIRTY_PAGES
            [ "$EXTRA" != race ] || export LAB_HEARTBEAT_RACE_PAGES=1
            case "$EXTRA" in
                dirty*) MODE=0; VCPUS=1; SLEEP=2
                    dirty_spec=${EXTRA#dirty}
                    export LAB_HEARTBEAT_DIRTY_MIB=${dirty_spec%%:*}
                    case "$dirty_spec" in
                        *:*) dirty_spec=${dirty_spec#*:}; export LAB_HEARTBEAT_DIRTY_LINES=${dirty_spec%%:*}
                            dirty_spec=${dirty_spec#*:}; export LAB_HEARTBEAT_DIRTY_MODE=${dirty_spec%%:*}
                            case "$dirty_spec" in *:*) export LAB_HEARTBEAT_DIRTY_PAGES=${dirty_spec#*:} ;; esac ;;
                        *) unset LAB_HEARTBEAT_DIRTY_LINES LAB_HEARTBEAT_DIRTY_MODE ;;
                    esac ;;
                *) unset LAB_HEARTBEAT_DIRTY_MIB ;;
            esac
            LAB_HEARTBEAT_VCPUS=$VCPUS LAB_HEARTBEAT_SMP=$MODE LAB_HEARTBEAT_TIMING=1 taskset 1 /lab/shared-probe heartbeat A "$SLEEP" 1 > "$R/heartbeat.log" 2>&1 &
            HEARTBEAT_PID=$!
            if [ "${LAB_HEARTBEAT_DIRTY_MIB+x}" = x ]; then
                attempt=0
                while ! grep -q '^L2_DIRTY_READY' "$R/heartbeat.log"; do
                    kill -0 "$HEARTBEAT_PID" || { cat "$R/heartbeat.log"; exit 1; }
                    attempt=$((attempt+1)); [ "$attempt" -lt 12000 ] || exit 1
                    sleep .01
                done
            fi
            printf '{"event":"trace_heartbeat","label":"%s","pid":%s}\n' "$TOKEN" "$HEARTBEAT_PID"
            ;;
        node0_bench)
            # The worker writes a private file; serial emits the complete records
            # only at collection, so passes do not block on the serial console.
            [ -z "${NODE0_BENCH_PID:-}" ] || exit 1
            BENCH_MASK=1
            [ "$(awk '/^cpu[0-9]+ / {n++} END {print n}' /proc/stat)" -le 1 ] || BENCH_MASK=2
            # Backward-compatible defaults for manual passes:duration commands.
            BENCH_ARGS=$EXTRA
            BENCH_PASSES=${BENCH_ARGS%%:*}; BENCH_ARGS=${BENCH_ARGS#*:}
            BENCH_MS=${BENCH_ARGS%%:*}
            BENCH_WINDOW=100; BENCH_STRIDE=4096
            if [ "$BENCH_ARGS" != "$BENCH_MS" ]; then
                BENCH_ARGS=${BENCH_ARGS#*:}
                BENCH_WINDOW=${BENCH_ARGS%%:*}; BENCH_STRIDE=${BENCH_ARGS#*:}
            fi
            taskset "$BENCH_MASK" /lab/shared-probe node0-bench "$BENCH_PASSES" "$BENCH_MS" "$TOKEN" "$BENCH_WINDOW" "$BENCH_STRIDE" > /ram/node0-bench.log 2>&1 &
            NODE0_BENCH_PID=$!
            attempt=0
            while ! grep -q '^{' /ram/node0-bench.log; do
                kill -0 "$NODE0_BENCH_PID" || { cat /ram/node0-bench.log; exit 1; }
                attempt=$((attempt+1)); [ "$attempt" -lt 3000 ] || exit 1
                sleep .001
            done
            head -n 1 /ram/node0-bench.log
            ;;
        node0_bench_collect)
            [ -n "${NODE0_BENCH_PID:-}" ] || exit 1
            kill -TERM "$NODE0_BENCH_PID" 2>/dev/null || true
            wait "$NODE0_BENCH_PID"
            NODE0_BENCH_PID=
            sed -n '/^NODE0_BENCH_JSON /p' /ram/node0-bench.log
            printf '{"event":"trace_node0_bench_end","label":"%s"}\n' "$TOKEN"
            ;;
        numa_seed)
            STATUS=$(/lab/shared-probe numa-seed "$EXTRA")
            printf '{"event":"trace_numa_seed","label":"%s","status":%s}\n' "$TOKEN" "$STATUS"
            ;;
        numa_check)
            STATUS=$(/lab/shared-probe numa-check "${EXTRA%:*}" "${EXTRA#*:}")
            printf '{"event":"trace_numa_check","label":"%s","status":%s}\n' "$TOKEN" "$STATUS"
            ;;
        numa_meminfo)
            STATUS=$(/lab/shared-probe numa-meminfo)
            MEM_INDEX=$NEXT
            [ "$EXTRA" != after ] || MEM_INDEX=$((NEXT - 1))
            for node in /sys/devices/system/node/node[0-9]*; do
                cat "$node/meminfo" > "$R/numa-${MEM_INDEX}-${EXTRA}-${node##*/}.meminfo"
            done
            printf '{"event":"trace_numa_meminfo","label":"%s","position":"%s","index":%s,"status":%s}\n' "$TOKEN" "$EXTRA" "$MEM_INDEX" "$STATUS"
            ;;
        heartbeat_check)
            /lab/shared-probe heartbeat-status "${EXTRA%:*}" "${EXTRA#*:}" > /ram/heartbeat-status
            STATUS=$(cat /ram/heartbeat-status)
            printf '{"event":"trace_heartbeat_check","label":"%s","status":%s}\n' "$TOKEN" "$STATUS"
            ;;
        run)
            [ "$RUNNING" -eq 0 ] || exit 1
            case "$INDEX" in ''|*[!0-9]*) exit 1 ;; esac
            if [ "$INDEX" -ne "$NEXT" ] || [ "$INDEX" -ge "$COUNT" ] || [ -n "$EXTRA" ]; then
                printf '{"event":"trace_error","label":"%s","reason":"command_order","next_index":%s}\n' "$TOKEN" "$NEXT"
                continue
            fi
            N=$(printf '%03d' "$INDEX")
            CMD_SHA=$(sha256sum "$T/cmd/$N.command"); CMD_SHA=${CMD_SHA%% *}
            cp "$T/cmd/$N.command" "$R/$N.command"
            cat /sys/class/block/vda/stat > "$R/$N.block-before"
            cpu_stat > "$R/$N.cpu-before"
            read START _ < /proc/uptime
            printf '{"event":"trace_start","label":"%s","index":%s,"command_sha256":"%s","start_s":%s}\n' "$TOKEN" "$INDEX" "$CMD_SHA" "$START"
            setsid "$B" chroot /newroot "/trace/cmd/$N.sh" </dev/null > "$R/$N.out" 2>&1 &
            COMMAND_PID=$!
            setsid "$B" sh -c 'sleep "$1"; echo timeout > "$2"; kill -TERM "-$3" 2>/dev/null || true; sleep 5; kill -KILL "-$3" 2>/dev/null || true' watchdog "$TIMEOUT" "$R/$N.timeout" "$COMMAND_PID" </dev/null >/dev/null 2>&1 &
            WATCHDOG_PID=$!
            RUN_TOKEN=$TOKEN
            RUNNING=1
            finish_command
            ;;
        ping)
            # Only shell builtins: first execution ACK, no FD/hash/cache diagnostics.
            printf '{"event":"trace_ping","label":"%s","boot_id":"%s","pid":%s,"next_index":%s}\n' "$TOKEN" "$BOOT" "$$" "$NEXT"
            ;;
        identity)
            READS_BEFORE=$(awk '{print $1}' /sys/class/block/vda/stat)
            read -r FD_LINE <&9
            FD_POSITION=$(awk '$1=="pos:" {print $2}' /proc/$$/fdinfo/9)
            FD_INODE=$(stat -Lc '%i' /proc/$$/fd/9)
            case "$(readlink /proc/$$/fd/9)" in *' (deleted)') FD_DELETED=true ;; *) FD_DELETED=false ;; esac
            STATE_SHA=$(sha256sum "$T/state"); STATE_SHA=${STATE_SHA%% *}
            AVAILABLE=$(awk '$1=="MemAvailable:" {print $2}' /proc/meminfo)
            CACHED=$(awk '$1=="Cached:" {print $2}' /proc/meminfo)
            READS_AFTER=$(awk '{print $1}' /sys/class/block/vda/stat)
            printf '{"event":"trace_identity","label":"%s","boot_id":"%s","pid":%s,"next_index":%s,"sentinel_sha256":"%s","fd_line":"%s","fd_ordinal":%s,"fd_position":%s,"fd_inode":%s,"fd_deleted":%s,"mem_available_kib":%s,"cached_kib":%s,"block_read_ios":%s}\n' "$TOKEN" "$BOOT" "$$" "$NEXT" "$STATE_SHA" "$FD_LINE" "$FD_ORDINAL" "$FD_POSITION" "$FD_INODE" "$FD_DELETED" "$AVAILABLE" "$CACHED" "$((READS_AFTER - READS_BEFORE))"
            FD_ORDINAL=$((FD_ORDINAL + 1))
            ;;
        export)
            grep '^flags[[:space:]]*:' /proc/cpuinfo > "$R/cpu-flags.txt"
            cat /proc/mounts > "$R/guest-mounts.txt"
            cat /proc/meminfo > "$R/meminfo.txt"
            cat /sys/class/block/vda/stat > "$R/block-final"
            dmesg > "$R/dmesg.txt"
            cp "$T/state" "$R/state"
            tar -C "$T" -czf /ram/results.tar.gz results
            SIZE=$(stat -c '%s' /ram/results.tar.gz)
            SHA=$(sha256sum /ram/results.tar.gz); SHA=${SHA%% *}
            printf 'TRACE_EXPORT_BEGIN %s %s %s\n' "$TOKEN" "$SIZE" "$SHA"
            # Ubuntu's static BusyBox has uuencode -m but no base64 applet.
            uuencode -m /ram/results.tar.gz results.tar.gz | sed '1d;$d'
            printf 'TRACE_EXPORT_END %s\n' "$TOKEN"
            printf '{"event":"trace_export","label":"%s","bytes":%s,"sha256":"%s"}\n' "$TOKEN" "$SIZE" "$SHA"
            ;;
        *) printf '{"event":"trace_error","label":"%s","reason":"unknown_operation"}\n' "$TOKEN" ;;
    esac
done
