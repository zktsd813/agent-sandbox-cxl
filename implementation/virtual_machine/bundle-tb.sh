#!/microvm/busybox sh
# One PTY and interactive shell per VM. FC command fences gate individual key chunks.
set -eu
keys=$1
idx=$2
state=/tmp/e2-tb
B=/microvm/busybox
if [ "$idx" = 0 ]; then
    "$B" mkdir "$state"
    "$B" mkfifo "$state/go" "$state/events"
fi
exec 3<>"$state/go" 4<>"$state/events"
if [ "$idx" = 0 ]; then
    (TRX_OUT="$state" TRX_CONTROL="$state/go" /e2-replay/trx pty "$keys" >&4 || true
     echo TB_EXIT >&4) </dev/null &
fi
while read -r tag ordinal rc rest <&4; do
    case "$tag" in
        SWE_CMD_START) [ "$ordinal" = "$idx" ]; echo go >&3 ;;
        SWE_CMD_END) [ "$ordinal" = "$idx" ]; [ "$rc" -ge 0 ] || exit 255; exit "$rc" ;;
        TB_EXIT) exit 254 ;;
    esac
done
exit 254
