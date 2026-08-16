#!/usr/bin/env python3
"""Report how this host lets GNU Radio reach specific audio nodes.

Run it on the machine the *flowgraph* runs on, with the virtual devices up
(i.e. while the stack is running, or after `wsjtx_audio.sh setup`):

    python scripts/audio_probe.py
    python scripts/audio_probe.py --node bigdish_tx.monitor --kind capture

It prints which ALSA PCMs exist, which pipewire/pulse nodes exist, and then
actually opens a GNU Radio audio block on the requested node through each
strategy, so a failure here is the same failure the flowgraph would hit.
"""

import argparse
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from gnuradio import audio  # noqa: E402

from bigdish_ssb import audio_devices  # noqa: E402


def show(title, lines):
    print(f"\n=== {title} ===")
    for line in lines or ["  (none)"]:
        print(f"  {line}")


def pcms(tool):
    try:
        out = subprocess.run([tool, "-L"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [ln for ln in out.splitlines()
            if ln and not ln[0].isspace() and ln.split(":")[0]
            in ("pulse", "pipewire", "default", "sysdefault")]


def nodes(kind):
    try:
        out = subprocess.run(["pactl", "list", "short", kind],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [ln.split("\t")[1] for ln in out.splitlines() if "\t" in ln]


def probe(node, kind, rate):
    print(f"\n=== opening {kind} on node '{node}' ===")
    available = nodes("sources" if kind == "capture" else "sinks")
    if node not in available:
        print(f"  node '{node}' does not exist as a {kind} target right now.")
        print("  The bigdish_* sinks only exist while the flowgraph runs with")
        print("  [audio] virtual_devices = true — start the stack first, or")
        print("  run 'scripts/wsjtx_audio.sh setup' to make one by hand.")
        print(f"  {kind} targets that do exist:")
        for name in available:
            print(f"    {name}")
        return False
    if kind == "capture":
        def factory(dev):
            return audio.source(rate, dev, True)
    else:
        def factory(dev):
            return audio.sink(rate, dev, True)

    for pcm, variables in audio_devices._NODE_STRATEGIES:
        var = variables[kind]
        try:
            audio_devices._open_node(
                lambda dev, _p=pcm: factory(_p), node, kind)
            print(f"  OK    ALSA '{pcm}' with {var}={node}")
            return True
        except RuntimeError as exc:
            print(f"  FAIL  ALSA '{pcm}' with {var}={node}: "
                  f"{str(exc).splitlines()[0]}")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default=None, help="pipewire/pulse node name")
    ap.add_argument("--kind", default=None, choices=["capture", "playback"])
    ap.add_argument("--rate", type=int, default=48000)
    args = ap.parse_args()

    show("ALSA PCMs for capture (arecord -L)", pcms("arecord"))
    show("ALSA PCMs for playback (aplay -L)", pcms("aplay"))
    show("pipewire/pulse sources", nodes("sources"))
    show("pipewire/pulse sinks", nodes("sinks"))
    show("what the UI dropdowns would offer (capture)",
         audio_devices.list_capture_devices())
    show("what the UI dropdowns would offer (playback)",
         audio_devices.list_playback_devices())

    targets = ([(args.node, args.kind or "capture")] if args.node else
               [("bigdish_tx.monitor", "capture"), ("bigdish_rx", "playback")])
    ok = all(probe(node, kind, args.rate) for node, kind in targets)
    print("\nall probes opened" if ok else
          "\nat least one probe failed — that is what the flowgraph hits too")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
