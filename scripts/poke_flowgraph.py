#!/usr/bin/env python3
"""Exercise the headless flowgraph's ZMQ plane without the UI.

Usage:
  python scripts/poke_flowgraph.py            # run the scripted checks
  python scripts/poke_flowgraph.py --watch    # just print status/burst/event msgs

Scripted checks (against a running `python -m bigdish_ssb.flowgraph --sim`):
  1. ping + get_status round-trip
  2. key up -> burst tx_start appears, status shows ptt=true
  3. refresh loop holds TX for 2 s, unkey -> tx_end appears
  4. key up then STOP refreshing -> watchdog unkeys within ~1 s
  5. FFT frames arriving at roughly the configured rate
"""

import argparse
import json
import sys
import time
import pathlib

import numpy as np
import zmq

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from bigdish_ssb.config import load_config


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    cfg = load_config(args.config)
    ctx = zmq.Context.instance()

    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.REQ_RELAXED, 1)
    req.setsockopt(zmq.REQ_CORRELATE, 1)
    req.setsockopt(zmq.RCVTIMEO, 1000)
    req.setsockopt(zmq.SNDTIMEO, 1000)
    req.connect(cfg.zmq.control)

    sub = ctx.socket(zmq.SUB)
    sub.connect(cfg.zmq.status)
    sub.setsockopt(zmq.SUBSCRIBE, b"")

    fft_sub = ctx.socket(zmq.SUB)
    fft_sub.connect(cfg.zmq.fft)
    fft_sub.setsockopt(zmq.SUBSCRIBE, b"")

    def cmd(c, **kw):
        req.send(json.dumps({"cmd": c, **kw}).encode())
        return json.loads(req.recv())

    def drain(seconds):
        """Collect (topic, payload) SUB messages for a period."""
        out = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if sub.poll(50):
                topic, raw = sub.recv_multipart()
                out.append((topic.decode(), json.loads(raw)))
        return out

    if args.watch:
        print("watching status/burst/event (ctrl-c to stop)...")
        while True:
            topic, raw = sub.recv_multipart()
            print(topic.decode(), json.dumps(json.loads(raw)))
        return 0

    failures = []

    def check(name, ok, detail=""):
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
        if not ok:
            failures.append(name)

    # 1. round-trip
    r = cmd("ping")
    check("ping", r.get("ok") is True, json.dumps(r.get("state", {}))[:100])

    # 2. key up
    drain(0.3)  # flush stale messages
    r = cmd("ptt", key=True)
    check("ptt on ack", r["ok"] and r["state"]["ptt"] is True)
    msgs = drain(0.5)
    starts = [m for t, m in msgs if t == "burst" and m.get("event") == "tx_start"]
    check("tx_start event", len(starts) == 1, str(starts))

    # 3. hold with refresh, then unkey
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        cmd("ptt_refresh")
        time.sleep(0.2)
    r = cmd("get_status")
    check("still keyed after 2s refresh", r["state"]["ptt"] is True)
    r = cmd("ptt", key=False)
    check("ptt off ack", r["ok"] and r["state"]["ptt"] is False)
    msgs = drain(0.7)
    ends = [m for t, m in msgs if t == "burst" and m.get("event") == "tx_end"]
    check("tx_end event", len(ends) == 1, str(ends))

    # 4. watchdog: key and go silent
    r = cmd("ptt", key=True)
    check("ptt on (watchdog test)", r["ok"])
    msgs = drain(1.5)  # no refreshes
    trips = [m for t, m in msgs if t == "event" and m.get("event") == "watchdog_unkey"]
    ends = [m for t, m in msgs if t == "burst" and m.get("event") == "tx_end"]
    r = cmd("get_status")
    check("watchdog unkeyed", r["state"]["ptt"] is False and len(trips) == 1,
          f"trips={trips}")
    check("watchdog tx_end", len(ends) == 1)

    # 5. FFT frames (drain the backlog first so we measure live rate)
    while fft_sub.poll(0):
        fft_sub.recv()
    n, t0 = 0, time.monotonic()
    fft_size = r["state"]["fft_size"]
    while time.monotonic() - t0 < 2.0:
        if fft_sub.poll(100):
            frame = np.frombuffer(fft_sub.recv(), dtype=np.float32)
            if len(frame) == fft_size:
                n += 1
    rate = n / 2.0
    check("fft frames", 5 <= rate <= 60, f"{rate:.1f} frames/s (size {fft_size})")

    # 6. controls round-trip
    r = cmd("set_freq", hz=r["state"]["center_freq"] + 100e3)
    check("set_freq offset move", r["ok"] and abs(r["state"]["offset"] - 100e3) < 1)
    r = cmd("set_sideband", sideband="lower")
    check("set_sideband", r["ok"] and r["state"]["sideband"] == "lower")
    r = cmd("set_sideband", sideband="upper")
    r = cmd("set_freq", hz=r["state"]["center_freq"])

    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
