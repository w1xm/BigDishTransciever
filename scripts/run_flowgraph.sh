#!/usr/bin/env bash
# Headless SSB flowgraph (real USRP). Add --sim for the software loopback.
cd "$(dirname "$0")/.." || exit 1
exec conda run --no-capture-output -n radioconda python -m bigdish_ssb.flowgraph "$@"
