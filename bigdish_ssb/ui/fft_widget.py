"""Spectrum + waterfall display fed by raw float32 FFT frames over ZMQ."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore, QtWidgets


class FftWidget(QtWidgets.QWidget):
    tune_requested = QtCore.pyqtSignal(float)  # absolute Hz, from click-to-tune

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        self._center = cfg.usrp.center_freq
        self._span = cfg.usrp.samp_rate
        self._dial = self._center
        self._fft_size = cfg.fft.size
        self._freqs_mhz = self._axis()

        rows = cfg.ui.waterfall_rows
        self._wf = np.full((rows, self._fft_size), -120.0, dtype=np.float32)
        self._wf_row = 0

        pg.setConfigOptions(antialias=False, useOpenGL=False)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        # ---- spectrum ----
        self._plot = pg.PlotWidget()
        self._plot.setLabel("bottom", "MHz")
        self._plot.setLabel("left", "dB")
        self._plot.setYRange(-120, 0)
        self._plot.setMouseEnabled(x=False, y=True)
        self._curve = self._plot.plot(pen=pg.mkPen("#40c040", width=1))
        self._dial_line = pg.InfiniteLine(
            pos=self._dial / 1e6, angle=90,
            pen=pg.mkPen("#ff8000", width=1, style=QtCore.Qt.DashLine))
        self._plot.addItem(self._dial_line)
        layout.addWidget(self._plot, stretch=2)

        # ---- waterfall ----
        self._wf_view = pg.PlotWidget()
        self._wf_view.setLabel("bottom", "MHz")
        self._wf_view.hideAxis("left")
        self._wf_view.setMouseEnabled(x=False, y=False)
        self._img = pg.ImageItem(axisOrder="row-major")
        self._img.setLookupTable(pg.colormap.get("viridis").getLookupTable(nPts=256))
        self._wf_view.addItem(self._img)
        self._levels = (-110.0, -30.0)
        layout.addWidget(self._wf_view, stretch=3)

        for w in (self._plot, self._wf_view):
            w.scene().sigMouseClicked.connect(self._on_click)

        # seed the image so setRect (in _reset_geometry) has dimensions to scale
        self._img.setImage(self._wf, autoLevels=False, levels=self._levels)
        self._reset_geometry()

    # ------------------------------------------------------------------

    def _axis(self):
        return (self._center + np.fft.fftshift(np.fft.fftfreq(
            self._fft_size, 1.0 / self._span))) / 1e6

    def _reset_geometry(self):
        self._freqs_mhz = self._axis()
        x0, x1 = self._freqs_mhz[0], self._freqs_mhz[-1]
        self._plot.setXRange(x0, x1, padding=0)
        self._wf_view.setXRange(x0, x1, padding=0)
        rows = self._wf.shape[0]
        self._img.setRect(QtCore.QRectF(x0, 0, x1 - x0, rows))
        self._dial_line.setPos(self._dial / 1e6)

    def set_levels(self, lo: float, hi: float):
        self._levels = (lo, hi)

    # ------------------------------------------------------------------
    # slots
    # ------------------------------------------------------------------

    def on_fft_frame(self, frame: np.ndarray):
        if len(frame) != self._fft_size:
            return
        self._curve.setData(self._freqs_mhz, frame)
        self._wf = np.roll(self._wf, 1, axis=0)
        self._wf[0] = frame
        self._img.setImage(self._wf, autoLevels=False, levels=self._levels)

    def on_radio_state(self, state: dict):
        changed = False
        if state.get("center_freq") and state["center_freq"] != self._center:
            self._center = state["center_freq"]
            changed = True
        if state.get("samp_rate") and state["samp_rate"] != self._span:
            self._span = state["samp_rate"]
            changed = True
        if state.get("fft_size") and state["fft_size"] != self._fft_size:
            self._fft_size = int(state["fft_size"])
            self._wf = np.full((self._wf.shape[0], self._fft_size), -120.0,
                               dtype=np.float32)
            changed = True
        dial = state.get("dial_freq")
        if dial and dial != self._dial:
            self._dial = dial
            self._dial_line.setPos(dial / 1e6)
        if changed:
            self._reset_geometry()

    def _on_click(self, ev):
        if ev.button() != QtCore.Qt.LeftButton or not ev.double():
            return
        scene_pt = ev.scenePos()
        for w in (self._plot, self._wf_view):
            vb = w.getPlotItem().vb
            if vb.sceneBoundingRect().contains(scene_pt):
                hz = vb.mapSceneToView(scene_pt).x() * 1e6
                self.tune_requested.emit(hz)
                return
