"""Main window: sidebar (sequencer or bench banner) | spectrum + controls + PTT."""

from __future__ import annotations

import logging

from PyQt5 import QtCore, QtWidgets

from bigdish_ssb.ui.audio_fft_widget import AudioFftWidget
from bigdish_ssb.ui.controls_panel import ControlsPanel
from bigdish_ssb.ui.fft_widget import FftWidget
from bigdish_ssb.ui.ptt_input import PttButton, PttKeyFilter
from bigdish_ssb.ui.radio_controller import Phase
from bigdish_ssb.ui.rigctl_server import RigctlServer

log = logging.getLogger("bigdish.ui")

BENCH_BANNER = "BENCH MODE — SEQUENCER BYPASSED, DO NOT USE ON THE DISH"


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, cfg, controller, sequencer_panel=None):
        super().__init__()
        self._cfg = cfg
        self._controller = controller
        title = "BigDish SSB"
        if controller.bench_mode:
            title += "  [BENCH]"
        self.setWindowTitle(title)

        central = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(4, 4, 4, 4)

        if controller.bench_mode:
            banner = QtWidgets.QLabel(BENCH_BANNER)
            banner.setAlignment(QtCore.Qt.AlignCenter)
            banner.setMinimumHeight(36)
            banner.setStyleSheet(
                "background-color: #b71c1c; color: #ffeb3b; font-weight: bold;"
                "font-size: 14px; border: 2px dashed #ffeb3b;")
            outer.addWidget(banner)

        body = QtWidgets.QHBoxLayout()
        outer.addLayout(body)

        # ---- sidebar ----
        sidebar = QtWidgets.QVBoxLayout()
        if sequencer_panel is not None:
            sidebar.addWidget(sequencer_panel, stretch=1)
        else:
            warn = QtWidgets.QLabel(
                "No sequencer.\nPTT keys the radio directly.")
            warn.setAlignment(QtCore.Qt.AlignCenter)
            warn.setStyleSheet(
                "background-color: #b71c1c; color: white; font-weight: bold;"
                "padding: 12px; border-radius: 6px;")
            sidebar.addWidget(warn)
            sidebar.addStretch(1)
        side_w = QtWidgets.QWidget()
        side_w.setLayout(sidebar)
        side_w.setFixedWidth(280)
        body.addWidget(side_w)

        # ---- center: spectrum over PTT ----
        center = QtWidgets.QVBoxLayout()
        self.fft = FftWidget(cfg)
        self.fft.tune_requested.connect(self._on_tune_click)
        center.addWidget(self.fft, stretch=1)

        self.ptt_button = PttButton(controller)
        center.addWidget(self.ptt_button)
        body.addLayout(center, stretch=1)

        # ---- right: radio controls ----
        self.controls = ControlsPanel(controller)
        self.audio_fft = AudioFftWidget(cfg)
        right = QtWidgets.QVBoxLayout()
        right.addWidget(self.controls)
        right.addWidget(self.audio_fft)
        right.addStretch(1)
        right_w = QtWidgets.QWidget()
        right_w.setLayout(right)
        right_w.setFixedWidth(300)
        body.addWidget(right_w)

        self.setCentralWidget(central)

        # ---- status bar ----
        self._fg_lamp = QtWidgets.QLabel("flowgraph: …")
        self._phase_lamp = QtWidgets.QLabel("")
        self.statusBar().addWidget(self._fg_lamp)
        self.statusBar().addPermanentWidget(self._phase_lamp)

        # ---- global key filter (foot pedal) ----
        self._key_filter = PttKeyFilter(controller, cfg.ui.ptt_key, self)
        QtWidgets.QApplication.instance().installEventFilter(self._key_filter)

        # ---- controller wiring ----
        link = controller._link
        link.fft_frame.connect(self.fft.on_fft_frame)
        link.mic_fft_frame.connect(self.audio_fft.on_mic_frame)
        link.spk_fft_frame.connect(self.audio_fft.on_spk_frame)
        controller.radio_state.connect(self.fft.on_radio_state)
        controller.radio_state.connect(self.audio_fft.on_radio_state)
        controller.flowgraph_alive.connect(self._on_alive)
        controller.phase_changed.connect(self._on_phase)
        controller.tx_denied.connect(
            lambda why: self.statusBar().showMessage(f"TX denied: {why}", 5000))
        controller.fault_raised.connect(self._on_fault)

        # ---- CAT server (WSJT-X etc.), off when rigctl_port is 0 ----
        self.rigctl = None
        if cfg.ui.rigctl_port:
            try:
                self.rigctl = RigctlServer(controller, cfg.ui.rigctl_port)
                self.rigctl.rejected.connect(
                    lambda why: self.statusBar().showMessage(f"CAT: {why}", 5000))
                self._cat_lamp = QtWidgets.QLabel(f"CAT :{self.rigctl.port}")
                self.statusBar().addPermanentWidget(self._cat_lamp)
            except RuntimeError as exc:
                # a busy port must not stop the operator using the radio
                log.error("CAT server disabled: %s", exc)
                self.statusBar().showMessage(f"CAT server disabled: {exc}", 10000)

        controller.refresh_audio_devices()
        self.resize(1280, 800)

    # ------------------------------------------------------------------

    def _on_tune_click(self, hz: float):
        self.controls.set_dial(hz)

    def _on_alive(self, alive: bool):
        self._fg_lamp.setText(f"flowgraph: {'OK' if alive else 'DEAD'}")
        self._fg_lamp.setStyleSheet(
            "color: #2e7d32;" if alive else "color: #c62828; font-weight: bold;")

    def _on_phase(self, phase: Phase):
        self._phase_lamp.setText(phase.value)

    def _on_fault(self, reason: str):
        QtWidgets.QMessageBox.critical(
            self, "Radio fault — transmitter unkeyed",
            f"{reason}\n\nThe radio has been unkeyed. Press the PTT button "
            f"once to acknowledge and re-enable.")
