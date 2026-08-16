"""Virtual audio endpoints for digital-mode software (WSJT-X, fldigi...).

GNU Radio opens ALSA PCMs, and the "pulse"/"pipewire" PCMs always attach to
whatever the *default* device is — so neither the flowgraph nor WSJT-X can
name the other. The fix is a pair of pipewire null sinks with stable names,
created here at flowgraph startup and removed at exit:

    bigdish_tx   WSJT-X plays into this; the flowgraph's mic reads its
                 monitor (select it as "Mic dev" for USB-D/LSB-D)
    bigdish_rx   the flowgraph plays RX audio into this; WSJT-X records its
                 monitor, and a loopback carries it on to the operator's
                 real speakers so voice operation is unchanged

Routing the flowgraph's own streams onto them does not need pactl at all:
the ALSA pulse plugin honours PULSE_SOURCE/PULSE_SINK at open time, which is
what the "pulse:<node>" device syntax in audio_devices does.

Everything here degrades to a no-op with a warning if pactl is missing or
the sound server refuses, because losing the digital-mode plumbing must
never stop the radio coming up.
"""

from __future__ import annotations

import logging
import subprocess

log = logging.getLogger("bigdish.flowgraph")

TX_SINK = "bigdish_tx"       # WSJT-X output -> our mic
RX_SINK = "bigdish_rx"       # our RX audio -> WSJT-X input
# Underscores, not spaces: pactl property values with whitespace or
# parentheses fail module initialisation.
TX_DESCRIPTION = "BigDish_TX_WSJTX_output"
RX_DESCRIPTION = "BigDish_RX_WSJTX_input"
# Monitoring delay the operator hears on RX audio. Low enough not to be
# distracting, high enough that pipewire does not fight for it.
LOOPBACK_LATENCY_MS = 40


def _pactl(*args: str) -> str | None:
    try:
        out = subprocess.run(["pactl", *args], capture_output=True, text=True,
                             timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("pactl %s failed: %s", " ".join(args), exc)
        return None
    if out.returncode != 0:
        log.warning("pactl %s failed: %s", " ".join(args), out.stderr.strip())
        return None
    return out.stdout.strip()


def _sink_exists(name: str) -> bool:
    listing = _pactl("list", "short", "sinks")
    if listing is None:
        return False
    return any(line.split("\t")[1:2] == [name] for line in listing.splitlines())


class VirtualAudio:
    """Owns the null sinks (and monitoring loopback) for their lifetime."""

    def __init__(self):
        self._modules: list[str] = []
        self.tx_sink = TX_SINK
        self.rx_sink = RX_SINK
        self.enabled = False

    def start(self, monitor_device: str = "") -> bool:
        """Create the endpoints. Returns True if they are usable.

        `monitor_device` is the sink the operator actually listens on; ""
        means the system default. RX audio is looped from bigdish_rx onto it
        so the speaker keeps working while WSJT-X reads the same audio at a
        fixed level, independent of the speaker volume control.
        """
        if _pactl("info") is None:
            log.warning("no pulse/pipewire server: virtual audio devices "
                        "disabled (WSJT-X will need manual routing)")
            return False

        for name, description in ((TX_SINK, TX_DESCRIPTION),
                                  (RX_SINK, RX_DESCRIPTION)):
            if _sink_exists(name):
                # left over from a crash, or a second instance: reuse rather
                # than stacking a duplicate module with the same name
                log.info("virtual sink '%s' already exists, reusing", name)
                continue
            module = _pactl("load-module", "module-null-sink",
                            f"sink_name={name}",
                            f"sink_properties=device.description={description}")
            if module is None:
                self.stop()
                return False
            self._modules.append(module)

        loopback_args = ["load-module", "module-loopback",
                         f"source={RX_SINK}.monitor",
                         f"latency_msec={LOOPBACK_LATENCY_MS}"]
        if monitor_device:
            loopback_args.append(f"sink={monitor_device}")
        module = _pactl(*loopback_args)
        if module is not None:
            self._modules.append(module)
        else:
            log.warning("RX monitor loopback failed; operator audio will not "
                        "reach the speakers while RX goes to %s", RX_SINK)

        self.enabled = True
        log.info("virtual audio ready: WSJT-X output -> '%s', WSJT-X input "
                 "<- '%s.monitor'", TX_SINK, RX_SINK)
        return True

    def stop(self):
        for module in reversed(self._modules):
            _pactl("unload-module", module)
        self._modules.clear()
        self.enabled = False
