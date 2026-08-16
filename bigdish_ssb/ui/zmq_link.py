"""ZMQ transport between the UI and the flowgraph process, as Qt signals.

Two daemon threads:
  * a REQ worker draining a priority queue of JSON commands ('ptt off' and
    emergency traffic jumps the queue),
  * a SUB listener for the status/burst/event topics and the raw FFT frames.

All results surface as Qt signals on the main thread. Nothing else in the
UI may touch these sockets.
"""

from __future__ import annotations

import itertools
import json
import logging
import queue
import threading
import time

import numpy as np
import zmq
from PyQt5 import QtCore

log = logging.getLogger("bigdish.ui.link")

PRIORITY_URGENT = 0   # emergency unkey
PRIORITY_NORMAL = 1

REQUEST_TIMEOUT_MS = 300
ALIVE_TIMEOUT_S = 3.0


class ZmqRadioLink(QtCore.QObject):
    status_received = QtCore.pyqtSignal(dict)
    burst_received = QtCore.pyqtSignal(dict)
    event_received = QtCore.pyqtSignal(dict)
    fft_frame = QtCore.pyqtSignal(object)          # np.ndarray float32
    mic_fft_frame = QtCore.pyqtSignal(object)      # np.ndarray float32 (audio)
    spk_fft_frame = QtCore.pyqtSignal(object)      # np.ndarray float32 (audio)
    command_finished = QtCore.pyqtSignal(dict, dict)  # request, reply
    command_failed = QtCore.pyqtSignal(dict, str)     # request, error
    alive_changed = QtCore.pyqtSignal(bool)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        self._ctx = zmq.Context.instance()
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._stop = threading.Event()
        self._last_status = 0.0
        self._alive = False

        self._req_thread = threading.Thread(
            target=self._req_loop, name="zmq-req", daemon=True)
        self._sub_thread = threading.Thread(
            target=self._sub_loop, name="zmq-sub", daemon=True)

        # liveness watched from the Qt side so the signal lands on the GUI thread
        self._alive_timer = QtCore.QTimer(self)
        self._alive_timer.timeout.connect(self._check_alive)
        self._alive_timer.start(500)

    def start(self):
        self._req_thread.start()
        self._sub_thread.start()

    def stop(self):
        self._stop.set()

    @property
    def alive(self) -> bool:
        return self._alive

    # ------------------------------------------------------------------

    def send(self, request: dict, urgent: bool = False):
        """Queue a JSON command; result arrives via command_finished/failed."""
        if request.get("cmd") == "ptt" and not request.get("key"):
            self._drop_queued_ptt()
        prio = PRIORITY_URGENT if urgent else PRIORITY_NORMAL
        self._queue.put((prio, next(self._seq), request))

    def _drop_queued_ptt(self):
        """Discard any key-down still waiting when an unkey is queued.

        The queue is priority-ordered, so an urgent unkey overtakes a normal
        key-down that has not gone out yet — and the flowgraph would then key
        *after* the unkey, with the UI's refresh timer already stopped, so the
        watchdog would trip and raise a fault. A key-down that an unkey has
        already caught up with is dead anyway. Other commands keep their
        original sequence numbers, so re-queueing does not reorder them.
        """
        kept = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item[2].get("cmd") != "ptt":
                kept.append(item)
            else:
                log.warning("dropping queued ptt %s overtaken by unkey",
                            item[2].get("key"))
        for item in kept:
            self._queue.put(item)

    def _check_alive(self):
        now_alive = (time.monotonic() - self._last_status) < ALIVE_TIMEOUT_S
        if now_alive != self._alive:
            self._alive = now_alive
            self.alive_changed.emit(now_alive)

    # ------------------------------------------------------------------
    # worker threads
    # ------------------------------------------------------------------

    def _make_req_socket(self):
        sock = self._ctx.socket(zmq.REQ)
        sock.setsockopt(zmq.REQ_RELAXED, 1)
        sock.setsockopt(zmq.REQ_CORRELATE, 1)
        sock.setsockopt(zmq.RCVTIMEO, REQUEST_TIMEOUT_MS)
        sock.setsockopt(zmq.SNDTIMEO, REQUEST_TIMEOUT_MS)
        sock.setsockopt(zmq.LINGER, 0)
        sock.connect(self._cfg.zmq.control)
        return sock

    def _req_loop(self):
        sock = self._make_req_socket()
        while not self._stop.is_set():
            try:
                _, _, request = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                sock.send(json.dumps(request).encode())
                reply = json.loads(sock.recv())
                self.command_finished.emit(request, reply)
            except zmq.ZMQError as exc:
                self.command_failed.emit(request, str(exc))
        sock.close(linger=0)

    def _sub_loop(self):
        status = self._ctx.socket(zmq.SUB)
        status.connect(self._cfg.zmq.status)
        status.setsockopt(zmq.SUBSCRIBE, b"")

        def fft_socket(addr):
            s = self._ctx.socket(zmq.SUB)
            s.connect(addr)
            s.setsockopt(zmq.SUBSCRIBE, b"")
            # frames are disposable; keep the receive queue shallow
            s.setsockopt(zmq.RCVHWM, 4)
            return s

        fft = fft_socket(self._cfg.zmq.fft)
        fft_signals = [
            (fft, self.fft_frame),
            (fft_socket(self._cfg.zmq.mic_fft), self.mic_fft_frame),
            (fft_socket(self._cfg.zmq.spk_fft), self.spk_fft_frame),
        ]

        poller = zmq.Poller()
        poller.register(status, zmq.POLLIN)
        for sock, _ in fft_signals:
            poller.register(sock, zmq.POLLIN)

        while not self._stop.is_set():
            ready = dict(poller.poll(200))
            if status in ready:
                topic, raw = status.recv_multipart()
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                topic = topic.decode()
                if topic == "status":
                    self._last_status = time.monotonic()
                    self.status_received.emit(payload)
                elif topic == "burst":
                    self.burst_received.emit(payload)
                elif topic == "event":
                    self.event_received.emit(payload)
            for sock, signal in fft_signals:
                if sock in ready:
                    frame = sock.recv()
                    # drain to the newest frame; stale spectra are worthless
                    while sock.poll(0):
                        frame = sock.recv()
                    signal.emit(np.frombuffer(frame, dtype=np.float32))
        status.close(linger=0)
        for sock, _ in fft_signals:
            sock.close(linger=0)
