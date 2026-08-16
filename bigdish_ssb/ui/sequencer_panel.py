"""Sidebar: sequencer connection, authentication, control, and status lamps."""

from __future__ import annotations

from PyQt5 import QtCore, QtWidgets

_PATH_STYLE = {
    0: ("SAFE", "#455a64"),
    1: ("RECEIVE", "#2e7d32"),
    2: ("TRANSMIT", "#c62828"),
    None: ("UNKNOWN", "#455a64"),
}


class SequencerPanel(QtWidgets.QGroupBox):
    def __init__(self, cfg, manager, parent=None):
        super().__init__("BigDish Sequencer", parent)
        self._manager = manager

        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()

        self.uri = QtWidgets.QLineEdit(cfg.sequencer.uri)
        self.user = QtWidgets.QLineEdit(cfg.sequencer.user)
        self.password = QtWidgets.QLineEdit()
        self.password.setEchoMode(QtWidgets.QLineEdit.Password)
        form.addRow("Server", self.uri)
        form.addRow("User", self.user)
        form.addRow("Password", self.password)
        layout.addLayout(form)

        self.connect_btn = QtWidgets.QPushButton("Connect && authenticate")
        self.connect_btn.clicked.connect(self._on_connect)
        layout.addWidget(self.connect_btn)

        init_row = QtWidgets.QHBoxLayout()
        self.init_btn = QtWidgets.QPushButton("Take control")
        self.init_btn.clicked.connect(self._on_init)
        # Explicitly NEVER pre-checked (protocol rule): kicking evicts the
        # current operator and force-safes the dish.
        self.kick_box = QtWidgets.QCheckBox("kick holder")
        init_row.addWidget(self.init_btn)
        init_row.addWidget(self.kick_box)
        layout.addLayout(init_row)

        self.release_btn = QtWidgets.QPushButton("Release control")
        self.release_btn.clicked.connect(self._on_release)
        layout.addWidget(self.release_btn)

        # manual RF path control (RX/SAFE only; TX belongs to the PTT flow)
        path_row = QtWidgets.QHBoxLayout()
        self.rx_btn = QtWidgets.QPushButton("Receive")
        self.rx_btn.clicked.connect(self._on_rx)
        self.safe_btn = QtWidgets.QPushButton("Safe")
        self.safe_btn.clicked.connect(self._on_safe)
        path_row.addWidget(self.rx_btn)
        path_row.addWidget(self.safe_btn)
        layout.addLayout(path_row)

        self.disconnect_btn = QtWidgets.QPushButton("Disconnect")
        self.disconnect_btn.clicked.connect(self._on_disconnect)
        layout.addWidget(self.disconnect_btn)

        # status lamps
        self.conn_lamp = self._lamp("DISCONNECTED", "#455a64")
        self.path_lamp = self._lamp("PATH: UNKNOWN", "#455a64")
        self.inhibit_lamp = self._lamp("TX INHIBITED", "#c62828")
        for lamp in (self.conn_lamp, self.path_lamp, self.inhibit_lamp):
            layout.addWidget(lamp)

        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        layout.addWidget(self.log, stretch=1)

        manager.rf_path_changed.connect(self._on_rf_path)
        manager.fault.connect(lambda r: self._log(f"FAULT: {r}"))
        manager.demoted.connect(
            lambda s, r, c: self._log(f"demoted -> {getattr(s, 'name', s)}: {r} ({c})"))
        manager.connection_changed.connect(self._on_connection)
        manager.action_finished.connect(self._on_action)
        manager.state_changed.connect(self._refresh)

        self._busy(False)
        self._refresh()

    # ------------------------------------------------------------------

    @staticmethod
    def _lamp(text, color):
        lbl = QtWidgets.QLabel(text)
        lbl.setAlignment(QtCore.Qt.AlignCenter)
        lbl.setMinimumHeight(28)
        lbl.setProperty("baseColor", color)
        lbl.setStyleSheet(
            f"background-color: {color}; color: white; border-radius: 4px; "
            f"font-weight: bold;")
        return lbl

    @staticmethod
    def _set_lamp(lamp, text, color):
        lamp.setText(text)
        lamp.setStyleSheet(
            f"background-color: {color}; color: white; border-radius: 4px; "
            f"font-weight: bold;")

    def _log(self, msg: str):
        self.log.appendPlainText(msg)

    def _busy(self, busy: bool):
        for b in (self.connect_btn, self.init_btn, self.release_btn,
                  self.disconnect_btn):
            b.setEnabled(not busy)
        initialized = (not busy and self._manager.initialized)
        self.rx_btn.setEnabled(initialized)
        self.safe_btn.setEnabled(initialized)

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def _on_connect(self):
        self._busy(True)
        self._log(f"connecting to {self.uri.text()}...")
        self._manager.connect_and_auth(
            self.uri.text().strip(), self.user.text().strip(),
            self.password.text())

    def _on_init(self):
        kick = self.kick_box.isChecked()
        if kick:
            resp = QtWidgets.QMessageBox.warning(
                self, "Kick current operator?",
                "This evicts whoever currently controls the dish and forces "
                "the RF path SAFE. Continue?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No)
            if resp != QtWidgets.QMessageBox.Yes:
                return
        self._busy(True)
        self._manager.init(kick_others=kick)

    def _on_release(self):
        self._busy(True)
        self._manager.release_control()

    def _on_disconnect(self):
        self._busy(True)
        self._manager.disconnect()

    def _on_rx(self):
        self._busy(True)
        self._manager.go_rx()

    def _on_safe(self):
        self._busy(True)
        self._manager.go_safe()

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------

    def _on_action(self, name: str, ok: bool, detail: str):
        self._busy(False)
        self._log(f"{name}: {'ok' if ok else 'FAILED'} {detail}".rstrip())
        self.kick_box.setChecked(False)
        self._refresh()

    def _on_rf_path(self, path, tx_inhibit: bool):
        text, color = _PATH_STYLE.get(int(path) if path is not None else None,
                                      _PATH_STYLE[None])
        self._set_lamp(self.path_lamp, f"PATH: {text}", color)
        if tx_inhibit:
            self._set_lamp(self.inhibit_lamp, "TX INHIBITED", "#c62828")
        else:
            self._set_lamp(self.inhibit_lamp, "TX OK", "#2e7d32")
        self._log(f"rf path -> {text}, inhibit={tx_inhibit}")

    def _on_connection(self, up: bool, detail: str):
        self._log(f"connection {'up' if up else 'DOWN'} {detail}".rstrip())
        if not up:
            self._set_lamp(self.inhibit_lamp, "TX INHIBITED", "#c62828")
        self._refresh()

    def _refresh(self):
        client = self._manager.client
        if client is None or not client.connected:
            self._set_lamp(self.conn_lamp, "DISCONNECTED", "#455a64")
            return
        state = client.state
        color = {"CONNECTED": "#ff8f00", "AUTHENTICATED": "#1565c0",
                 "INITIALIZED": "#2e7d32"}.get(state.name, "#455a64")
        self._set_lamp(self.conn_lamp, state.name, color)
