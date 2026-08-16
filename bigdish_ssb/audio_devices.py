"""ALSA audio device enumeration for the flowgraph process.

GNU Radio's audio.source/sink take ALSA PCM names. This module lists the
PCMs visible on the machine the *flowgraph* runs on (which may not be the
machine the UI runs on), so the UI can populate device dropdowns via the
ZMQ `list_audio` command.
"""

from __future__ import annotations

import os
import re
import subprocess

# Tried in order when the configured device fails to open.
FALLBACK_DEVICES = ["pipewire", "pulse", "default"]


def _list_pcms(tool: str) -> list[str]:
    """Parse `arecord -L` / `aplay -L` output into PCM names."""
    try:
        out = subprocess.run([tool, "-L"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    names = []
    for line in out.splitlines():
        # device names start at column 0; descriptions are indented
        if line and not line[0].isspace():
            name = line.strip()
            # skip the null device and the plugin zoo nobody picks by hand
            if name == "null" or re.match(r"^(dmix|dsnoop|surround|iec958|hdmi|front|usbstream|lavrate|samplerate|speexrate|upmix|vdownmix)", name):
                continue
            names.append(name)
    return names


def _list_pulse_nodes(kind: str) -> list[str]:
    """pipewire/pulse nodes as "pulse:<name>" pseudo-devices.

    An ALSA "pulse" PCM always lands on the *default* node, so naming a
    specific one (the WSJT-X sinks, say) needs the env-var route in
    `open_with_fallback`. These entries make those nodes selectable.
    """
    try:
        out = subprocess.run(["pactl", "list", "short", kind],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    names = []
    for line in out.splitlines():
        fields = line.split("\t")
        if len(fields) > 1 and fields[1]:
            names.append(f"pulse:{fields[1]}")
    return names


def list_capture_devices() -> list[str]:
    return _list_pcms("arecord") + _list_pulse_nodes("sources")


def list_playback_devices() -> list[str]:
    return _list_pcms("aplay") + _list_pulse_nodes("sinks")


def _open(factory, device: str):
    """Open one device, honouring the "pulse:<node>" form.

    The ALSA pulse plugin reads PULSE_SOURCE/PULSE_SINK when the PCM is
    opened, and GNU Radio's audio blocks open in their constructor, so
    setting the variable around the call is enough to pin one block to one
    node without disturbing anything else in the process.
    """
    if not device.startswith("pulse:"):
        return factory(device)

    node = device.split(":", 1)[1]
    # a monitor is a source; anything else being opened for capture is too
    var = "PULSE_SOURCE" if node.endswith(".monitor") else "PULSE_SINK"
    previous = os.environ.get(var)
    os.environ[var] = node
    try:
        return factory("pulse")
    finally:
        if previous is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = previous


def open_with_fallback(factory, configured: str, kind: str, log=None):
    """Try `factory(device)` with the configured name, then the fallbacks.

    Returns (block, device_name_used). Raises the last error if nothing opens.
    """
    candidates = [configured] if configured else []
    candidates += [d for d in FALLBACK_DEVICES if d not in candidates]
    last_exc = None
    for dev in candidates:
        try:
            blk = _open(factory, dev)
            if log and dev != configured:
                log.warning("%s device '%s' unavailable, using '%s'",
                            kind, configured or "(default)", dev)
            return blk, dev
        except RuntimeError as exc:
            last_exc = exc
    raise RuntimeError(
        f"could not open any {kind} device (tried {candidates})") from last_exc
