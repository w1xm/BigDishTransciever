"""Small audio-band spectrum monitor.

Shows the mic input spectrum while keyed and the demodulated RX audio
otherwise, so the operator can see at a glance whether audio is actually
flowing on either side. Fed by the flowgraph's mic_fft/spk_fft ZMQ streams;
which stream gets drawn follows the radio's reported PTT state.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtWidgets

DISPLAY_MAX_HZ = 6000.0  # SSB audio lives below 3 kHz; show 2x for context

RX_PEN = pg.mkPen("#40c040", width=1)
TX_PEN = pg.mkPen("#ff8000", width=1)


class AudioFftWidget(QtWidgets.QWidget):
    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self._size = cfg.fft.audio_size
        bin_hz = cfg.audio.samp_rate / self._size
        self._nshow = min(self._size // 2, int(DISPLAY_MAX_HZ / bin_hz) + 1)
        self._freqs_khz = np.arange(self._nshow) * bin_hz / 1e3
        self._ptt = False

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._plot = pg.PlotWidget()
        self._plot.setTitle("RX audio")
        self._plot.setLabel("bottom", "kHz")
        self._plot.setYRange(-120, 0)
        self._plot.setXRange(0, DISPLAY_MAX_HZ / 1e3, padding=0)
        self._plot.setMouseEnabled(x=False, y=False)
        self._curve = self._plot.plot(pen=RX_PEN)
        layout.addWidget(self._plot)
        self.setFixedHeight(220)

    # ------------------------------------------------------------------
    # slots
    # ------------------------------------------------------------------

    def on_mic_frame(self, frame: np.ndarray):
        if self._ptt:
            self._draw(frame)

    def on_spk_frame(self, frame: np.ndarray):
        if not self._ptt:
            self._draw(frame)

    def on_radio_state(self, state: dict):
        ptt = bool(state.get("ptt"))
        if ptt != self._ptt:
            self._ptt = ptt
            self._plot.setTitle("Mic (TX)" if ptt else "RX audio")
            self._curve.setPen(TX_PEN if ptt else RX_PEN)

    def _draw(self, frame: np.ndarray):
        if len(frame) != self._size:
            return
        self._curve.setData(self._freqs_khz, frame[:self._nshow])
