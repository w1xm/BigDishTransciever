#!/usr/bin/env bash
# Full bench stack with zero hardware: sim flowgraph + UI in bench mode.
cd "$(dirname "$0")/.." || exit 1
conda run --no-capture-output -n radioconda python -m bigdish_ssb.flowgraph --sim "$@" &
FG_PID=$!
trap 'kill $FG_PID 2>/dev/null' EXIT
sleep 3
conda run --no-capture-output -n radioconda python -m bigdish_ssb.ui --no-sequencer "$@"
