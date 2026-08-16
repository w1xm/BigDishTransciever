"""ZMQ control/status plane for the headless flowgraph.

ControlServer  - REP socket: JSON commands from the UI, JSON replies.
                 Every reply embeds a full state snapshot.
                 Also runs the PTT watchdog: while keyed, the UI must send
                 'ptt'/'ptt_refresh' at least every WATCHDOG_SECS or the
                 radio is unkeyed (fail-safe against a dead UI/link).
StatusPublisher- PUB socket: 'status' heartbeat at 1 Hz, 'burst' events from
                 the burst gate, 'event' for faults/watchdog trips.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time

import zmq

log = logging.getLogger("bigdish.flowgraph")

WATCHDOG_SECS = 0.75
POLL_MS = 50
STATUS_PERIOD = 1.0


class StatusPublisher(threading.Thread):
    """Owns the PUB socket; other threads publish via the thread-safe queue."""

    def __init__(self, ctx: zmq.Context, endpoint: str, tb):
        super().__init__(name="status-pub", daemon=True)
        self._sock = ctx.socket(zmq.PUB)
        self._sock.bind(endpoint)
        self._tb = tb
        self._queue: queue.Queue = queue.Queue()
        # NB: not _stop — that shadows Thread._stop(), which join() calls
        self._stopping = threading.Event()

    def publish(self, topic: str, payload: dict):
        self._queue.put((topic, payload))

    def stop(self):
        self._stopping.set()

    def run(self):
        next_status = time.monotonic()
        while not self._stopping.is_set():
            timeout = max(0.0, next_status - time.monotonic())
            try:
                topic, payload = self._queue.get(timeout=min(timeout, 0.2))
                self._send(topic, payload)
            except queue.Empty:
                pass
            if time.monotonic() >= next_status:
                self._send("status", self._tb.get_state())
                next_status = time.monotonic() + STATUS_PERIOD
        self._sock.close(linger=0)

    def _send(self, topic: str, payload: dict):
        try:
            self._sock.send_multipart(
                [topic.encode(), json.dumps(payload).encode()])
        except zmq.ZMQError as exc:
            log.warning("status publish failed: %s", exc)


class ControlServer(threading.Thread):
    """REP command socket + PTT watchdog, one thread."""

    def __init__(self, ctx: zmq.Context, endpoint: str, tb,
                 publisher: StatusPublisher):
        super().__init__(name="control-rep", daemon=True)
        self._sock = ctx.socket(zmq.REP)
        self._sock.bind(endpoint)
        self._tb = tb
        self._pub = publisher
        # NB: not _stop — that shadows Thread._stop(), which join() calls
        self._stopping = threading.Event()
        self._last_ptt_cmd = 0.0

    def stop(self):
        self._stopping.set()

    def run(self):
        poller = zmq.Poller()
        poller.register(self._sock, zmq.POLLIN)
        try:
            while not self._stopping.is_set():
                if dict(poller.poll(POLL_MS)).get(self._sock):
                    raw = self._sock.recv()
                    self._sock.send(json.dumps(self._dispatch(raw)).encode())
                self._check_watchdog()
        finally:
            if self._tb.ptt:
                self._tb.set_ptt(False)
            self._sock.close(linger=0)

    # ------------------------------------------------------------------

    def _check_watchdog(self):
        if self._tb.ptt and time.monotonic() - self._last_ptt_cmd > WATCHDOG_SECS:
            log.error("PTT watchdog tripped: no refresh for %.2fs, unkeying",
                      time.monotonic() - self._last_ptt_cmd)
            self._tb.set_ptt(False)
            self._pub.publish("event", {
                "event": "watchdog_unkey",
                "reason": f"no ptt refresh for {WATCHDOG_SECS}s",
            })

    def _dispatch(self, raw: bytes) -> dict:
        try:
            req = json.loads(raw)
            cmd = req["cmd"]
        except (ValueError, KeyError) as exc:
            return {"ok": False, "error": f"bad request: {exc}"}

        try:
            handler = getattr(self, f"_cmd_{cmd}", None)
            if handler is None:
                return self._reply(False, error=f"unknown command '{cmd}'")
            return handler(req)
        except Exception as exc:
            log.exception("command %s failed", cmd)
            return self._reply(False, error=str(exc))

    def _reply(self, ok: bool, **extra) -> dict:
        out = {"ok": ok, "state": self._tb.get_state()}
        out.update(extra)
        return out

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    def _cmd_ping(self, req):
        return self._reply(True)

    def _cmd_get_status(self, req):
        return self._reply(True)

    def _cmd_ptt(self, req):
        key = bool(req.get("key"))
        self._last_ptt_cmd = time.monotonic()
        self._tb.set_ptt(key)
        return self._reply(True)

    def _cmd_ptt_refresh(self, req):
        self._last_ptt_cmd = time.monotonic()
        return self._reply(True)

    def _cmd_set_freq(self, req):
        if self._tb.ptt:
            return self._reply(False, error="refusing to retune while keyed")
        self._tb.set_dial_freq(float(req["hz"]))
        return self._reply(True)

    def _cmd_set_sideband(self, req):
        self._tb.set_sideband(str(req["sideband"]))
        return self._reply(True)

    def _cmd_set_tx_processing(self, req):
        self._tb.set_tx_processing(str(req["value"]))
        return self._reply(True)

    def _cmd_set_ssb_cutoffs(self, req):
        self._tb.set_ssb_cutoffs(float(req["low"]), float(req["high"]))
        return self._reply(True)

    def _cmd_set_rx_gain(self, req):
        self._tb.set_rx_gain(float(req["value"]))
        return self._reply(True)

    def _cmd_set_tx_gain(self, req):
        self._tb.set_tx_gain(float(req["value"]))
        return self._reply(True)

    def _cmd_set_af_gain(self, req):
        self._tb.set_af_gain(float(req["value"]))
        return self._reply(True)

    def _cmd_set_mic_gain(self, req):
        self._tb.set_mic_gain(float(req["value"]))
        return self._reply(True)

    def _cmd_set_tx_drive(self, req):
        self._tb.set_tx_drive(float(req["value"]))
        return self._reply(True)

    def _cmd_list_audio(self, req):
        from bigdish_ssb import audio_devices
        return self._reply(
            True,
            capture=audio_devices.list_capture_devices(),
            playback=audio_devices.list_playback_devices())

    def _cmd_set_audio_devices(self, req):
        if self._tb.ptt:
            return self._reply(False, error="refusing to change audio devices while keyed")
        self._tb.set_audio_devices(req.get("mic"), req.get("speaker"))
        return self._reply(True)
