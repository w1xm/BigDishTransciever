"""RadioController: the single choke point for keying and tuning the radio.

Every PTT source (on-screen button, keyboard/foot pedal, a future rigctld
server) calls ptt_press()/ptt_release() here, and nothing else in the UI is
allowed to send 'ptt' over ZMQ.

Safety ordering (normal mode):
  press   -> sequencer request_tx() blocks until rf_path==TX && !tx_inhibit
          -> only then ZMQ 'ptt on'
  release -> ZMQ 'ptt off' FIRST (urgent queue), wait for tx_end telemetry
          -> then sequencer request_rx()
  any fault/demotion/disconnect/flowgraph-death while keyed
          -> emergency_unkey(): urgent ZMQ 'ptt off', phase FAULT, PTT
             disabled until the operator acknowledges.

Bench mode (--no-sequencer) collapses the state machine to RX_IDLE<->KEYED;
the flowgraph watchdog and the burst gate's max_burst dead man still apply.
"""

from __future__ import annotations

import enum
import logging
import threading

from PyQt5 import QtCore

log = logging.getLogger("bigdish.ui.controller")

SEQUENCER_TIMEOUT_S = 5.0
PTT_REFRESH_MS = 200
TX_END_WAIT_MS = 1000


class Phase(enum.Enum):
    DISABLED = "disabled"        # not allowed to TX (no seq control / no flowgraph)
    RX_IDLE = "rx idle"
    TX_REQUESTED = "sequencing"  # waiting for the dish to reach TX path
    KEYED = "transmitting"
    UNKEYING = "unkeying"
    RX_REQUESTED = "returning to rx"
    FAULT = "fault"


class RadioController(QtCore.QObject):
    phase_changed = QtCore.pyqtSignal(object)      # Phase
    tx_denied = QtCore.pyqtSignal(str)
    fault_raised = QtCore.pyqtSignal(str)
    radio_state = QtCore.pyqtSignal(dict)          # last flowgraph state snapshot
    flowgraph_alive = QtCore.pyqtSignal(bool)

    # internal: sequencer worker results marshalled back to the GUI thread
    _seq_tx_done = QtCore.pyqtSignal(bool, str)
    _seq_rx_done = QtCore.pyqtSignal(bool, str)

    def __init__(self, cfg, link, sequencer=None, bench_mode=False, parent=None):
        """link: ZmqRadioLink. sequencer: SequencerManager or None (bench)."""
        super().__init__(parent)
        self.cfg = cfg
        self.bench_mode = bench_mode
        self._link = link
        self._seq = sequencer
        self._phase = Phase.DISABLED if not bench_mode else Phase.RX_IDLE
        self._press_sources: set[str] = set()
        self._last_state: dict = {}

        self._refresh_timer = QtCore.QTimer(self)
        self._refresh_timer.setInterval(PTT_REFRESH_MS)
        self._refresh_timer.timeout.connect(self._send_refresh)

        self._tx_end_timer = QtCore.QTimer(self)
        self._tx_end_timer.setSingleShot(True)
        self._tx_end_timer.setInterval(TX_END_WAIT_MS)
        self._tx_end_timer.timeout.connect(self._after_tx_end)

        link.command_finished.connect(self._on_command_finished)
        link.command_failed.connect(self._on_command_failed)
        link.status_received.connect(self._on_status)
        link.burst_received.connect(self._on_burst)
        link.event_received.connect(self._on_event)
        link.alive_changed.connect(self._on_alive_changed)

        self._seq_tx_done.connect(self._on_seq_tx_done)
        self._seq_rx_done.connect(self._on_seq_rx_done)

        if sequencer is not None:
            sequencer.fault.connect(self._on_seq_fault)
            sequencer.demoted.connect(self._on_seq_demoted)
            sequencer.connection_changed.connect(self._on_seq_connection)
            sequencer.rf_path_changed.connect(self._on_seq_rf_path)
            sequencer.state_changed.connect(self._update_enable)

    # ------------------------------------------------------------------
    # public API (button / keyboard / future rigctld)
    # ------------------------------------------------------------------

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def last_state(self) -> dict:
        return self._last_state

    def ptt_press(self, source: str):
        self._press_sources.add(source)
        if self._phase is Phase.DISABLED:
            # feedback for pedal/keyboard users who can't see a greyed button
            if not self._link.alive:
                self.tx_denied.emit("flowgraph not running")
            elif self._seq is not None and not self._seq.initialized:
                self.tx_denied.emit("not initialized with the sequencer")
            return
        if self._phase is not Phase.RX_IDLE:
            return
        if not self._link.alive:
            self.tx_denied.emit("flowgraph not running")
            return
        if self.bench_mode:
            self._set_phase(Phase.KEYED)
            self._send_ptt(True)
            self._refresh_timer.start()
            return
        if self._seq is None or not self._seq.initialized:
            self.tx_denied.emit("not initialized with the sequencer")
            return
        self._set_phase(Phase.TX_REQUESTED)
        threading.Thread(target=self._seq_tx_worker, name="seq-tx",
                         daemon=True).start()

    def ptt_release(self, source: str):
        self._press_sources.discard(source)
        if self._press_sources:
            return  # another source (pedal, button...) still holding
        if self._phase is Phase.KEYED:
            self._begin_unkey()
        # if TX_REQUESTED, _on_seq_tx_done notices the empty press set

    def set_dial_freq(self, hz: float):
        self._link.send({"cmd": "set_freq", "hz": float(hz)})

    def set_param(self, name: str, value):
        allowed = {"rx_gain": "set_rx_gain", "tx_gain": "set_tx_gain",
                   "af_gain": "set_af_gain", "mic_gain": "set_mic_gain",
                   "tx_drive": "set_tx_drive", "sideband": "set_sideband",
                   "tx_processing": "set_tx_processing"}
        cmd = allowed[name]
        key = "sideband" if name == "sideband" else "value"
        self._link.send({"cmd": cmd, key: value})

    def set_ssb_cutoffs(self, low: float, high: float):
        self._link.send({"cmd": "set_ssb_cutoffs",
                         "low": float(low), "high": float(high)})

    def set_audio_devices(self, mic: str | None, speaker: str | None):
        self._link.send({"cmd": "set_audio_devices", "mic": mic, "speaker": speaker})

    def refresh_audio_devices(self):
        self._link.send({"cmd": "list_audio"})

    def emergency_unkey(self, reason: str):
        """Unconditional, immediate RF stop. Safe to call from any state."""
        log.error("EMERGENCY UNKEY: %s", reason)
        self._refresh_timer.stop()
        self._tx_end_timer.stop()
        self._send_ptt(False, urgent=True)
        self._press_sources.clear()
        self._set_phase(Phase.FAULT)
        self.fault_raised.emit(reason)

    def acknowledge_fault(self):
        if self._phase is Phase.FAULT:
            self._set_phase(self._idle_phase())

    # ------------------------------------------------------------------
    # press/release flow
    # ------------------------------------------------------------------

    def _seq_tx_worker(self):
        try:
            self._seq.request_tx_blocking(timeout=SEQUENCER_TIMEOUT_S)
            self._seq_tx_done.emit(True, "")
        except Exception as exc:
            self._seq_tx_done.emit(False, str(exc))

    def _on_seq_tx_done(self, ok: bool, detail: str):
        if self._phase is not Phase.TX_REQUESTED:
            return  # a fault already intervened
        if ok and self._press_sources:
            self._set_phase(Phase.KEYED)
            self._send_ptt(True)
            self._refresh_timer.start()
            return
        if ok:
            # operator let go while the dish was switching: never key, but the
            # dish is now in TX path, so walk it back to RX.
            self._request_rx_path()
        else:
            self.tx_denied.emit(detail or "sequencer denied TX")
            self._request_rx_path()

    def _begin_unkey(self):
        self._set_phase(Phase.UNKEYING)
        self._refresh_timer.stop()
        self._send_ptt(False, urgent=True)
        self._tx_end_timer.start()  # backstop if tx_end telemetry never comes

    def _on_burst(self, payload: dict):
        if payload.get("event") == "tx_end" and self._phase is Phase.UNKEYING:
            self._tx_end_timer.stop()
            self._after_tx_end()

    def _after_tx_end(self):
        if self._phase is not Phase.UNKEYING:
            return
        if self.bench_mode:
            self._set_phase(Phase.RX_IDLE)
        else:
            self._request_rx_path()

    def _request_rx_path(self):
        self._set_phase(Phase.RX_REQUESTED)

        def worker():
            try:
                self._seq.request_rx_blocking(timeout=SEQUENCER_TIMEOUT_S)
                self._seq_rx_done.emit(True, "")
            except Exception as exc:
                self._seq_rx_done.emit(False, str(exc))

        threading.Thread(target=worker, name="seq-rx", daemon=True).start()

    def _on_seq_rx_done(self, ok: bool, detail: str):
        if self._phase is not Phase.RX_REQUESTED:
            return
        if ok:
            self._set_phase(self._idle_phase())
        else:
            # radio is already unkeyed; surface the stuck path as a fault
            self._set_phase(Phase.FAULT)
            self.fault_raised.emit(f"failed to return dish to RX: {detail}")

    # ------------------------------------------------------------------
    # ZMQ plumbing
    # ------------------------------------------------------------------

    def _send_ptt(self, key: bool, urgent: bool = False):
        self._link.send({"cmd": "ptt", "key": key}, urgent=urgent or not key)

    def _send_refresh(self):
        self._link.send({"cmd": "ptt_refresh"})

    def _on_command_finished(self, request: dict, reply: dict):
        if "state" in reply:
            self._last_state = reply["state"]
        if request.get("cmd") == "ptt" and request.get("key"):
            if not reply.get("ok") and self._phase is Phase.KEYED:
                self.emergency_unkey(f"flowgraph refused ptt: {reply.get('error')}")

    def _on_command_failed(self, request: dict, error: str):
        cmd = request.get("cmd")
        if cmd == "ptt" and request.get("key"):
            if self._phase is Phase.KEYED:
                self.emergency_unkey(f"ptt command failed: {error}")
        elif cmd == "ptt" and not request.get("key"):
            # keep hammering until the link watchdog is sure to have fired
            log.error("ptt-off delivery failed (%s); flowgraph watchdog is "
                      "the backstop", error)

    def _on_status(self, payload: dict):
        self._last_state = payload
        self.radio_state.emit(payload)

    def _on_event(self, payload: dict):
        if payload.get("event") == "watchdog_unkey":
            if self._phase in (Phase.KEYED, Phase.UNKEYING):
                self.emergency_unkey("flowgraph watchdog unkeyed the radio")

    def _on_alive_changed(self, alive: bool):
        self.flowgraph_alive.emit(alive)
        if not alive and self._phase in (Phase.TX_REQUESTED, Phase.KEYED,
                                         Phase.UNKEYING):
            self.emergency_unkey("lost contact with the flowgraph")
        self._update_enable()

    # ------------------------------------------------------------------
    # sequencer events
    # ------------------------------------------------------------------

    def _on_seq_fault(self, reason: str):
        self.emergency_unkey(f"sequencer fault: {reason}")

    def _on_seq_demoted(self, new_state, reason: str, code: str):
        if self._phase in (Phase.TX_REQUESTED, Phase.KEYED, Phase.UNKEYING,
                           Phase.RX_REQUESTED):
            self.emergency_unkey(f"demoted by sequencer: {reason} ({code})")
        else:
            self._update_enable()

    def _on_seq_connection(self, up: bool, detail: str):
        if not up and self._phase in (Phase.TX_REQUESTED, Phase.KEYED,
                                      Phase.UNKEYING, Phase.RX_REQUESTED):
            self.emergency_unkey(f"sequencer connection lost: {detail}")
        else:
            self._update_enable()

    def _on_seq_rf_path(self, path, tx_inhibit: bool):
        # pessimistic guard: if the dish leaves TX or inhibits while we're
        # keyed, stop RF now (server force-safes on faults/eviction)
        if self._phase is Phase.KEYED and tx_inhibit:
            self.emergency_unkey("sequencer re-asserted TX inhibit while keyed")
        self._update_enable()

    # ------------------------------------------------------------------

    def _idle_phase(self) -> Phase:
        if self.bench_mode:
            return Phase.RX_IDLE if self._link.alive else Phase.DISABLED
        ready = (self._link.alive and self._seq is not None
                 and self._seq.initialized)
        return Phase.RX_IDLE if ready else Phase.DISABLED

    def _update_enable(self):
        if self._phase in (Phase.RX_IDLE, Phase.DISABLED):
            self._set_phase(self._idle_phase())

    def _set_phase(self, phase: Phase):
        if phase is not self._phase:
            self._phase = phase
            log.info("phase -> %s", phase.value)
            self.phase_changed.emit(phase)
