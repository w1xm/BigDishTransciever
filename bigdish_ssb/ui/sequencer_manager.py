"""Qt-side wrapper around the BigDish SequencerClient.

Owns the (single) client instance, converts its worker-thread callbacks
into Qt signals (the Bridge pattern from BigDish's status_window.py), and
runs every blocking call on a background thread so the GUI never stalls.

Only RadioController may call request_tx()/request_rx(); the panel uses
connect/auth/init/demote/disconnect.
"""

from __future__ import annotations

import logging
import threading

from PyQt5 import QtCore

from bigdish_ssb._sequencer_import import import_sequencer_client

log = logging.getLogger("bigdish.ui.sequencer")


class SequencerManager(QtCore.QObject):
    # mirrored client callbacks (always on the GUI thread)
    rf_path_changed = QtCore.pyqtSignal(object, bool)     # RFPath, tx_inhibit
    fault = QtCore.pyqtSignal(str)
    demoted = QtCore.pyqtSignal(object, str, str)         # ClientState, reason, code
    connection_changed = QtCore.pyqtSignal(bool, str)     # up, detail
    # background-action results
    action_finished = QtCore.pyqtSignal(str, bool, str)   # name, ok, detail
    state_changed = QtCore.pyqtSignal()                   # poll client props after this

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        self._mod = import_sequencer_client(cfg.sequencer.client_path)
        self._client = None
        self._busy = threading.Lock()

    # enums for other modules (imported lazily from the sibling repo)
    @property
    def ClientState(self):
        return self._mod.ClientState

    @property
    def RFPath(self):
        return self._mod.RFPath

    @property
    def client(self):
        return self._client

    @property
    def initialized(self) -> bool:
        return (self._client is not None
                and self._client.state is self._mod.ClientState.INITIALIZED)

    @property
    def tx_ok(self) -> bool:
        return self._client is not None and self._client.tx_ok

    # ------------------------------------------------------------------
    # connection lifecycle (called by the sidebar panel)
    # ------------------------------------------------------------------

    def connect_and_auth(self, uri: str, user: str, password: str):
        def action():
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
            self._client = self._mod.SequencerClient(
                uri, user, password,
                auto_reconnect=True,
                on_rf_path_change=lambda p, i: self.rf_path_changed.emit(p, i),
                on_fault=lambda r: self.fault.emit(r),
                on_demote=lambda s, r, c: self.demoted.emit(s, r, c),
                on_connection_change=lambda up, d: self.connection_changed.emit(up, d),
            )
            self._client.connect()
            self._client.auth()
            self._client.get_rf_path()  # seed; broadcasts keep us current after

        self._run_bg("connect", action)

    def init(self, kick_others: bool = False):
        # kick_others must never default to True (protocol.md rule); the
        # panel only passes True after an explicit operator confirmation.
        def action():
            self._client.init(kick_others=kick_others)
            # Fresh control starts in SAFE; go straight to RECEIVE so the
            # operator isn't deaf until the first PTT cycle.
            self._client.request_rx()

        self._run_bg("init", action)

    def go_rx(self):
        self._run_bg("rx", lambda: self._client.request_rx())

    def go_safe(self):
        self._run_bg("safe", lambda: self._client.safe())

    def release_control(self):
        self._run_bg(
            "release",
            lambda: self._client.demote(self._mod.ClientState.AUTHENTICATED))

    def disconnect(self):
        def action():
            if self._client is not None:
                self._client.close()
        self._run_bg("disconnect", action)

    # ------------------------------------------------------------------
    # TX path transitions (called ONLY by RadioController)
    # ------------------------------------------------------------------

    def request_tx_blocking(self, timeout: float = 5.0):
        """Blocks until rf_path==TX and tx_inhibit==False (or raises).
        Must be called from a worker thread, never the GUI thread."""
        self._client.request_tx(timeout=timeout)

    def request_rx_blocking(self, timeout: float = 5.0):
        self._client.request_rx(timeout=timeout)

    # ------------------------------------------------------------------

    def _run_bg(self, name: str, fn):
        if not self._busy.acquire(blocking=False):
            self.action_finished.emit(name, False, "another action is in progress")
            return

        def runner():
            try:
                fn()
                ok, detail = True, ""
            except Exception as exc:
                ok, detail = False, str(exc)
                log.warning("sequencer %s failed: %s", name, exc)
            finally:
                self._busy.release()
            self.action_finished.emit(name, ok, detail)
            self.state_changed.emit()

        threading.Thread(target=runner, name=f"seq-{name}", daemon=True).start()
