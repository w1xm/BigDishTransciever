"""Radio controls: frequency, sideband, gains, audio levels, audio devices."""

from __future__ import annotations

import math

from PyQt5 import QtCore, QtWidgets

# AF gain runs on a dB taper: the RX chain has no AGC, so a weak band signal
# can need ~100x while a strong one wants unity, and a linear slider can't
# cover both usefully. The wire format stays linear (multiply_const on the
# demod output) — only the slider is in dB. Bottom of travel is mute.
AF_DB_MIN = -20
AF_DB_MAX = 40


def af_db_to_gain(db: int) -> float:
    return 0.0 if db <= AF_DB_MIN else 10 ** (db / 20)


def af_gain_to_db(gain: float) -> int:
    if gain <= 0:
        return AF_DB_MIN
    return max(AF_DB_MIN, min(AF_DB_MAX, round(20 * math.log10(gain))))


class ControlsPanel(QtWidgets.QGroupBox):
    def __init__(self, controller, parent=None):
        super().__init__("Radio", parent)
        self._controller = controller
        self._updating = False  # guard: don't echo remote state back as commands

        form = QtWidgets.QFormLayout(self)

        self.freq = QtWidgets.QDoubleSpinBox()
        self.freq.setDecimals(6)
        self.freq.setRange(50.0, 6000.0)
        self.freq.setSingleStep(0.001)  # 1 kHz
        self.freq.setSuffix(" MHz")
        self.freq.setValue(controller.cfg.usrp.center_freq / 1e6)
        self.freq.setKeyboardTracking(False)
        self.freq.valueChanged.connect(self._on_freq)
        form.addRow("Dial", self.freq)

        self.sideband = QtWidgets.QComboBox()
        self.sideband.addItems(["upper", "lower"])
        self.sideband.currentTextChanged.connect(
            self._guarded(lambda v: controller.set_param("sideband", v)))
        form.addRow("Sideband", self.sideband)

        self.rx_gain = self._slider(form, "RX gain", 0, 40,
                                    controller.cfg.usrp.rx_gain,
                                    lambda v: controller.set_param("rx_gain", v),
                                    lambda v: f"{v:d} dB")

        # 0.1 dB steps: the ceiling is usually only a few dB, too coarse for
        # the whole-dB steps the other gain sliders use
        max_tx_gain = controller.cfg.usrp.max_tx_gain
        self.tx_gain = self._slider(form, "TX gain", 0, max_tx_gain * 10,
                                    min(controller.cfg.usrp.tx_gain, max_tx_gain) * 10,
                                    lambda v: controller.set_param("tx_gain", v / 10),
                                    lambda v: f"{v / 10:.1f} dB")
        self.tx_gain.setToolTip(f"Limited to {max_tx_gain:g} dB by config "
                                "(usrp.max_tx_gain)")

        self.af_gain = self._slider(
            form, "AF gain", AF_DB_MIN, AF_DB_MAX,
            af_gain_to_db(controller.cfg.radio.af_gain),
            lambda v: controller.set_param("af_gain", af_db_to_gain(v)),
            lambda v: "mute" if v <= AF_DB_MIN else f"{v:+d} dB")
        self.af_gain.setToolTip("Speaker level. Bottom of travel mutes.")

        self.mic_gain = self._slider(form, "Mic gain", 0, 300,
                                     controller.cfg.radio.mic_gain * 100,
                                     lambda v: controller.set_param("mic_gain", v / 100),
                                     lambda v: f"{v / 100:.2f} lin")

        self.tx_drive = self._slider(form, "TX drive", 0, 100,
                                     controller.cfg.radio.tx_drive * 100,
                                     lambda v: controller.set_param("tx_drive", v / 100),
                                     lambda v: f"{v / 100:.2f} lin")

        self.mic_dev = QtWidgets.QComboBox()
        self.spk_dev = QtWidgets.QComboBox()
        for combo in (self.mic_dev, self.spk_dev):
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(14)
        self.mic_dev.activated.connect(
            self._guarded(lambda _: controller.set_audio_devices(
                self.mic_dev.currentText(), None)))
        self.spk_dev.activated.connect(
            self._guarded(lambda _: controller.set_audio_devices(
                None, self.spk_dev.currentText())))
        refresh = QtWidgets.QPushButton("↻")
        refresh.setFixedWidth(28)
        refresh.setToolTip("Re-scan audio devices on the flowgraph host")
        refresh.clicked.connect(controller.refresh_audio_devices)

        mic_row = QtWidgets.QHBoxLayout()
        mic_row.addWidget(self.mic_dev)
        mic_row.addWidget(refresh)
        form.addRow("Mic dev", mic_row)
        form.addRow("Spkr dev", self.spk_dev)

        controller.radio_state.connect(self.on_radio_state)
        controller._link.command_finished.connect(self._on_command_finished)

    # ------------------------------------------------------------------

    def _slider(self, form, label, lo, hi, value, cb, fmt):
        """Slider + live value readout, added to `form` as one row.

        `fmt` turns the raw slider integer into display text and carries the
        units, since slider position alone says nothing about scale.
        """
        s = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        s.setRange(int(lo), int(hi))
        s.setValue(int(value))
        s.valueChanged.connect(self._guarded(cb))

        readout = QtWidgets.QLabel(fmt(s.value()))
        readout.setMinimumWidth(56)  # room for the widest text, e.g. "-20 dB"
        readout.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        # not _guarded: the readout must follow remote state too
        s.valueChanged.connect(lambda v: readout.setText(fmt(v)))

        row = QtWidgets.QHBoxLayout()
        row.addWidget(s)
        row.addWidget(readout)
        form.addRow(label, row)
        return s

    def _guarded(self, cb):
        def wrapped(v):
            if not self._updating:
                cb(v)
        return wrapped

    def _on_freq(self, mhz: float):
        if not self._updating:
            self._controller.set_dial_freq(mhz * 1e6)

    def set_dial(self, hz: float):
        self._updating = True
        try:
            self.freq.setValue(hz / 1e6)
        finally:
            self._updating = False
        self._controller.set_dial_freq(hz)

    # ------------------------------------------------------------------

    def on_radio_state(self, state: dict):
        """Sync widgets from the flowgraph's 1 Hz heartbeat."""
        self._updating = True
        try:
            if "dial_freq" in state and not self.freq.hasFocus():
                self.freq.setValue(state["dial_freq"] / 1e6)
            if "sideband" in state:
                self.sideband.setCurrentText(state["sideband"])
            for slider, key, scale in (
                    (self.rx_gain, "rx_gain", 1), (self.tx_gain, "tx_gain", 10),
                    (self.mic_gain, "mic_gain", 100),
                    (self.tx_drive, "tx_drive", 100)):
                if key in state and not slider.isSliderDown():
                    slider.setValue(int(state[key] * scale))
            # af_gain travels the wire linear but shows in dB
            if "af_gain" in state and not self.af_gain.isSliderDown():
                self.af_gain.setValue(af_gain_to_db(state["af_gain"]))
            for combo, key in ((self.mic_dev, "mic_device"),
                               (self.spk_dev, "speaker_device")):
                name = state.get(key)
                if name and combo.currentText() != name:
                    if combo.findText(name) < 0:
                        combo.addItem(name)
                    combo.setCurrentText(name)
        finally:
            self._updating = False

    def _on_command_finished(self, request: dict, reply: dict):
        if request.get("cmd") != "list_audio" or not reply.get("ok"):
            return
        self._updating = True
        try:
            for combo, names in ((self.mic_dev, reply.get("capture", [])),
                                 (self.spk_dev, reply.get("playback", []))):
                current = combo.currentText()
                combo.clear()
                combo.addItems(names)
                if current and combo.findText(current) < 0:
                    combo.addItem(current)
                if current:
                    combo.setCurrentText(current)
        finally:
            self._updating = False
