#!/usr/bin/env bash
# Audio routing between WSJT-X and the flowgraph, on the machine the
# *flowgraph* runs on.
#
#   wsjtx_audio.sh status   what exists and what is connected to what
#   wsjtx_audio.sh setup    create the WSJT-X TX sink (idempotent)
#   wsjtx_audio.sh link     point the flowgraph's mic at that sink's monitor
#   wsjtx_audio.sh teardown remove the sink again
#
# Why this is needed: GNU Radio opens ALSA PCMs ("pipewire"/"pulse"), which
# always attach to the *default* device — [audio] mic_device cannot name a
# specific pipewire node. Two ways round that:
#
#   * launch the stack with PULSE_SOURCE=wsjt_tx.monitor (preferred: the ALSA
#     pulse plugin honours it, so the mic attaches correctly from the start),
#   * or run `link`, which moves the streams that are running right now.
#
# The routing itself:
#   TX  WSJT-X output -> null sink `wsjt_tx` -> its monitor -> flowgraph mic
#   RX  flowgraph speaker -> the normal output sink -> WSJT-X listens to that
#       sink's *monitor* (no extra sink needed; note the operator's speaker
#       volume rides on that monitor, so leave it at 100% or use a null sink)
set -u

SINK_NAME=wsjt_tx

need() { command -v "$1" >/dev/null || { echo "missing $1" >&2; exit 1; }; }
need pactl

# "<id>|<target>|<application name>" for every stream of a kind
# ("sink-inputs" = playing, "source-outputs" = recording).
streams() {
    pactl list "$1" | awk '
        /^(Sink Input|Source Output) #/ { id = $NF; sub("#", "", id); target = ""; seen = 0 }
        /^[ \t]*(Sink|Source): / { target = $2 }
        /application\.name = / && !seen {
            app = $0
            sub(/.*application\.name = "/, "", app)
            sub(/".*/, "", app)
            seen = 1
            print id "|" target "|" app
        }'
}

# Streams are matched by application name: GNU Radio's ALSA client appears as
# "ALSA plug-in [python3.x]", WSJT-X as "WSJT-X" or "ALSA plug-in [wsjtx]".
FG_PATTERN='gnuradio|gnu radio|python|audio_alsa'
WSJTX_PATTERN='wsjt'

find_stream() {  # kind, pattern -> id
    streams "$1" | awk -F'|' -v pat="$2" \
        'tolower($3) ~ pat { print $1; exit }'
}

sink_name_of() {  # sink id -> sink name
    pactl list short sinks | awk -v id="$1" '$1 == id { print $2 }'
}

status() {
    echo "=== ALSA PCMs the flowgraph can open (capture) ==="
    arecord -L 2>/dev/null | grep -E '^(pipewire|pulse|default)' || echo "  (none of pipewire/pulse/default!)"
    echo
    echo "=== sinks (playback targets) ==="
    pactl list short sinks
    echo
    echo "=== sources (capture targets; .monitor entries tap a sink) ==="
    pactl list short sources
    echo
    echo "=== who is playing (sink-inputs) ==="
    pactl list sink-inputs | grep -E 'Sink Input #|application.name =|Sink:' | sed 's/^/  /'
    echo
    echo "=== who is recording (source-outputs) ==="
    pactl list source-outputs | grep -E 'Source Output #|application.name =|Source:' | sed 's/^/  /'
    echo
    echo "=== streams this script recognises ==="
    local fg_rec fg_play wx_play wx_rec
    fg_rec=$(find_stream source-outputs "$FG_PATTERN")
    fg_play=$(find_stream sink-inputs "$FG_PATTERN")
    wx_play=$(find_stream sink-inputs "$WSJTX_PATTERN")
    wx_rec=$(find_stream source-outputs "$WSJTX_PATTERN")
    echo "  flowgraph mic      : ${fg_rec:-not found (is the stack running?)}"
    echo "  flowgraph speaker  : ${fg_play:-not found}"
    echo "  WSJT-X output      : ${wx_play:-not found (WSJT-X only opens it when transmitting or on Test)}"
    echo "  WSJT-X input       : ${wx_rec:-not found}"
}

setup() {
    if pactl list short sinks | grep -q "[[:space:]]$SINK_NAME[[:space:]]"; then
        echo "sink '$SINK_NAME' already exists"
    else
        pactl load-module module-null-sink \
            sink_name=$SINK_NAME \
            sink_properties=device.description=WSJT-X_TX >/dev/null || exit 1
        echo "created sink '$SINK_NAME'"
    fi
    cat <<EOF

In WSJT-X (Settings -> Audio):
  Output: WSJT-X_TX            (this sink; its monitor feeds our mic input)
  Input:  Monitor of <the sink the flowgraph plays to>

Then start the stack with its mic pinned to this sink's monitor:

  PULSE_SOURCE=${SINK_NAME}.monitor scripts/run_stack.sh

That env var is honoured by the ALSA pulse plugin GNU Radio opens, so the
capture attaches to the right source at startup and survives restarts —
unlike '$0 link', which can only move streams that already exist.
EOF
}

link() {
    pactl list short sinks | grep -q "[[:space:]]$SINK_NAME[[:space:]]" \
        || { echo "sink '$SINK_NAME' missing; run '$0 setup' first" >&2; exit 1; }

    # TX: WSJT-X plays into the null sink, the flowgraph's mic listens to its
    # monitor. Both streams are moved, so it does not matter which device
    # either program actually selected.
    local fg_rec wx_play fg_play fg_sink
    fg_rec=$(find_stream source-outputs "$FG_PATTERN")
    if [ -n "$fg_rec" ]; then
        pactl move-source-output "$fg_rec" "${SINK_NAME}.monitor" \
            && echo "flowgraph mic      <- ${SINK_NAME}.monitor"
    else
        echo "flowgraph mic      : not found; start the stack first" >&2
    fi

    wx_play=$(find_stream sink-inputs "$WSJTX_PATTERN")
    if [ -n "$wx_play" ]; then
        pactl move-sink-input "$wx_play" "$SINK_NAME" \
            && echo "WSJT-X output      -> $SINK_NAME"
    else
        echo "WSJT-X output      : not open yet — start a transmission (or Tune)" \
             "and re-run '$0 link'"
    fi

    # RX: point WSJT-X's capture at the monitor of whatever sink the
    # flowgraph is actually playing to, so it hears the demodulated audio.
    fg_play=$(find_stream sink-inputs "$FG_PATTERN")
    wx_rec=$(find_stream source-outputs "$WSJTX_PATTERN")
    if [ -n "$fg_play" ] && [ -n "$wx_rec" ]; then
        fg_sink=$(sink_name_of "$(streams sink-inputs | awk -F'|' -v id="$fg_play" \
            '$1 == id { print $2 }')")
        if [ -n "$fg_sink" ]; then
            pactl move-source-output "$wx_rec" "${fg_sink}.monitor" \
                && echo "WSJT-X input       <- ${fg_sink}.monitor"
        fi
    fi
}

teardown() {
    local id
    id=$(pactl list short modules | awk -v s="sink_name=$SINK_NAME" '$0 ~ s {print $1}')
    [ -n "$id" ] || { echo "sink '$SINK_NAME' not loaded"; return; }
    pactl unload-module "$id" && echo "removed sink '$SINK_NAME'"
}

case "${1:-status}" in
    status) status ;;
    setup) setup ;;
    link) link ;;
    teardown) teardown ;;
    *) echo "usage: $0 {status|setup|link|teardown}" >&2; exit 2 ;;
esac
