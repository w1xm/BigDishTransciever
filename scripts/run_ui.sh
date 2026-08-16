#!/usr/bin/env bash
# Operator UI (sequencer required). Add --no-sequencer only for bench work.
cd "$(dirname "$0")/.." || exit 1
exec conda run --no-capture-output -n radioconda python -m bigdish_ssb.ui "$@"
