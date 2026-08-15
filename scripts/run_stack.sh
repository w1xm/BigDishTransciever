#!/usr/bin/env bash
# Launch the whole app — headless flowgraph + operator UI — as one unit.
# Ctrl-C, closing the UI, or killing this script tears down both processes.
#
#   run_stack.sh                  real USRP, sequencer-enforced PTT
#   run_stack.sh --sim            software-loopback flowgraph instead
#   run_stack.sh --no-sequencer   BENCH MODE UI (PTT keys the radio directly)
#   --config PATH, -v             forwarded to both processes
set -u
cd "$(dirname "$0")/.." || exit 1

FG_ARGS=() UI_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --sim) FG_ARGS+=("$1") ;;
        --no-sequencer) UI_ARGS+=("$1") ;;
        --config) FG_ARGS+=("$1" "$2"); UI_ARGS+=("$1" "$2"); shift ;;
        -v|--verbose) FG_ARGS+=("$1"); UI_ARGS+=("$1") ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

# activate instead of `conda run` so the PIDs we hold are the actual
# python processes, not a wrapper that may orphan them on kill
eval "$(conda shell.bash hook)" && conda activate radioconda || exit 1

UI_PID=""
cleanup() {
    trap - INT TERM EXIT
    # TERM is a clean shutdown for the flowgraph: it unkeys before exiting
    kill "$FG_PID" ${UI_PID:+"$UI_PID"} 2>/dev/null
    wait 2>/dev/null
}
trap cleanup INT TERM EXIT

python -m bigdish_ssb.flowgraph "${FG_ARGS[@]}" &
FG_PID=$!

# let the flowgraph bind its ZMQ sockets before the UI connects
sleep 3
if ! kill -0 "$FG_PID" 2>/dev/null; then
    echo "flowgraph exited during startup" >&2
    exit 1
fi

python -m bigdish_ssb.ui "${UI_ARGS[@]}" &
UI_PID=$!

# both run in the background so signal traps can fire immediately;
# whichever process exits first ends the stack and cleanup reaps the other
wait -n "$FG_PID" "$UI_PID"
RC=$?
cleanup
exit "$RC"
