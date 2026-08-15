#!/usr/bin/env bash
# Full bench stack with zero hardware: sim flowgraph + UI in bench mode.
exec "$(dirname "$0")/run_stack.sh" --sim --no-sequencer "$@"
