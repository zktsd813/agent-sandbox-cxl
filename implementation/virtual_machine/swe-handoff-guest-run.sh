#!/bin/sh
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
    NEXT=$((NEXT + 1))
    TIMED_OUT=false; [ ! -e "$R/$N.timeout" ] || TIMED_OUT=true
    END_EVENT=trace_end
    printf '{"event":"%s","label":"%s","run_label":"%s","index":%s,"rc":%s,"start_s":%s,"end_s":%s,"next_index":%s,"timed_out":%s}\n' "$END_EVENT" "$TOKEN" "$RUN_TOKEN" "$INDEX" "$RC" "$START" "$END" "$NEXT" "$TIMED_OUT" > "$R/$N.json"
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
        numa_meminfo)
            STATUS=$(/lab/shared-probe numa-meminfo)
            MEM_INDEX=$NEXT
            [ "$EXTRA" != after ] || MEM_INDEX=$((NEXT - 1))
            for node in /sys/devices/system/node/node[0-9]*; do
                cat "$node/meminfo" > "$R/numa-${MEM_INDEX}-${EXTRA}-${node##*/}.meminfo"
            done
            printf '{"event":"trace_numa_meminfo","label":"%s","position":"%s","index":%s,"status":%s}\n' "$TOKEN" "$EXTRA" "$MEM_INDEX" "$STATUS"
            ;;
        heartbeat_wait)
            /lab/shared-probe heartbeat-status "${EXTRA%:*}" "${EXTRA#*:}" > /ram/heartbeat-status
            STATUS=$(cat /ram/heartbeat-status)
            printf '{"event":"trace_heartbeat_wait","label":"%s","status":%s}\n' "$TOKEN" "$STATUS"
            ;;
        run)
            [ "$RUNNING" -eq 0 ] || exit 1
            case "$INDEX" in ''|*[!0-9]*) exit 1 ;; esac
            if [ "$INDEX" -ne "$NEXT" ] || [ "$INDEX" -ge "$COUNT" ] || [ -n "$EXTRA" ]; then
                printf '{"event":"trace_error","label":"%s","reason":"command_order","next_index":%s}\n' "$TOKEN" "$NEXT"
                continue
            fi
            N=$(printf '%03d' "$INDEX")
            cp "$T/cmd/$N.command" "$R/$N.command"
            cat /sys/class/block/vda/stat > "$R/$N.block-before"
            cpu_stat > "$R/$N.cpu-before"
            read START _ < /proc/uptime
            printf '{"event":"trace_start","label":"%s","index":%s,"start_s":%s}\n' "$TOKEN" "$INDEX" "$START"
            setsid "$B" chroot /newroot "/trace/cmd/$N.sh" </dev/null > "$R/$N.out" 2>&1 &
            COMMAND_PID=$!
            setsid "$B" sh -c 'sleep "$1"; echo timeout > "$2"; kill -TERM "-$3" 2>/dev/null || true; sleep 5; kill -KILL "-$3" 2>/dev/null || true' watchdog "$TIMEOUT" "$R/$N.timeout" "$COMMAND_PID" </dev/null >/dev/null 2>&1 &
            WATCHDOG_PID=$!
            RUN_TOKEN=$TOKEN
            RUNNING=1
            finish_command
            ;;
        ping)
            printf '{"event":"trace_ping","label":"%s","boot_id":"%s","pid":%s,"next_index":%s}\n' "$TOKEN" "$BOOT" "$$" "$NEXT"
            ;;
        export)
            grep '^flags[[:space:]]*:' /proc/cpuinfo > "$R/cpu-flags.txt"
            cat /proc/mounts > "$R/guest-mounts.txt"
            cat /proc/meminfo > "$R/meminfo.txt"
            cat /sys/class/block/vda/stat > "$R/block-final"
            dmesg > "$R/dmesg.txt"
            tar -C "$T" -czf /ram/results.tar.gz results
            SIZE=$(stat -c '%s' /ram/results.tar.gz)
            printf 'TRACE_EXPORT_BEGIN %s %s\n' "$TOKEN" "$SIZE"
            # Ubuntu's static BusyBox has uuencode -m but no base64 applet.
            uuencode -m /ram/results.tar.gz results.tar.gz | sed '1d;$d'
            printf 'TRACE_EXPORT_END %s\n' "$TOKEN"
            printf '{"event":"trace_export","label":"%s","bytes":%s}\n' "$TOKEN" "$SIZE"
            ;;
        *) printf '{"event":"trace_error","label":"%s","reason":"unknown_operation"}\n' "$TOKEN" ;;
    esac
done
