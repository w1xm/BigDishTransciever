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


# How to reach one specific pipewire/pulse node through ALSA, in the order
# we try them. Which of these exists differs per host — a machine may have
# the pulse plugin, the pipewire plugin, or both — and asking for a PCM that
# is not installed raises, so we try each rather than assuming.
_NODE_STRATEGIES = (
    ("pulse", {"capture": "PULSE_SOURCE", "playback": "PULSE_SINK"}),
    ("pipewire", {"capture": "PIPEWIRE_NODE", "playback": "PIPEWIRE_NODE"}),
    ("default", {"capture": "PULSE_SOURCE", "playback": "PULSE_SINK"}),
)


def node_exists(node: str, kind: str) -> bool:
    """Is `node` a real source/sink? Unknown (no pactl) counts as yes."""
    known = _list_pulse_nodes("sources" if kind == "capture" else "sinks")
    return not known or f"pulse:{node}" in known


def _open_node(factory, node: str, kind: str, log=None):
    """Open ALSA on one named pipewire/pulse node.

    The plugins read their target from the environment when the PCM is
    opened, and GNU Radio's audio blocks open inside their constructor, so
    setting the variable around the call pins this one block without
    disturbing anything else in the process.

    The node is checked against the server's list first: naming one that
    does not exist for this direction (a typo, or a sink where a source was
    wanted) still *constructs* a working-looking block, and only blows up as
    "check topology failed" when the graph starts — far too late to fall
    back, and fatal to the whole flowgraph.
    """
    if not node_exists(node, kind):
        raise RuntimeError(
            f"no {kind} node named '{node}' "
            f"(capture wants a source, e.g. '<sink>.monitor'; "
            f"playback wants a sink)")

    last_exc = None
    for pcm, variables in _NODE_STRATEGIES:
        var = variables[kind]
        previous = os.environ.get(var)
        os.environ[var] = node
        try:
            block = factory(pcm)
            if log:
                log.info("%s node '%s' opened via ALSA '%s' (%s)",
                         kind, node, pcm, var)
            return block
        except RuntimeError as exc:
            last_exc = exc
        finally:
            if previous is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = previous
    raise RuntimeError(
        f"could not open {kind} node '{node}' through any ALSA plugin "
        f"(tried {', '.join(p for p, _ in _NODE_STRATEGIES)})") from last_exc


def open_device(factory, device: str, kind: str, log=None):
    """Open exactly this device, honouring the "pulse:<node>" form.

    No fallback: used for an explicit operator choice, where quietly opening
    something else would be worse than an error.
    """
    if device.startswith("pulse:"):
        return _open_node(factory, device.split(":", 1)[1], kind, log)
    return factory(device)


_open = open_device


def open_with_fallback(factory, configured: str, kind: str, log=None):
    """Try `factory(device)` with the configured name, then the fallbacks.

    Returns (block, device_name_used). Raises the last error if nothing opens.
    """
    candidates = [configured] if configured else []
    candidates += [d for d in FALLBACK_DEVICES if d not in candidates]
    last_exc = None
    for dev in candidates:
        try:
            blk = _open(factory, dev, kind, log)
            if log and dev != configured:
                # falling back off a named node means audio is routed
                # somewhere other than asked for — say so loudly
                level = log.error if str(configured).startswith("pulse:") else log.warning
                level("%s device '%s' unavailable, using '%s'",
                      kind, configured or "(default)", dev)
            return blk, dev
        except RuntimeError as exc:
            last_exc = exc
    raise RuntimeError(
        f"could not open any {kind} device (tried {candidates})") from last_exc
