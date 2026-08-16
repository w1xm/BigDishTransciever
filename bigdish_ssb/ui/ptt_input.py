"""PTT input sources: the on-screen button and a global key (foot pedal).

Both are momentary and both route through RadioController.ptt_press/release
with distinct source names, so holding the pedal and clicking the button
simultaneously behaves sanely (unkey only when every source lets go).
"""

from __future__ import annotations

from PyQt5 import QtCore, QtGui, QtWidgets

from bigdish_ssb.ui.radio_controller import Phase

_PHASE_STYLE = {
    Phase.DISABLED: ("PTT unavailable", "#606060"),
    Phase.RX_IDLE: ("PTT", "#2e7d32"),
    Phase.TX_REQUESTED: ("SEQUENCING…", "#ff8f00"),
    Phase.KEYED: ("TRANSMITTING", "#c62828"),
    Phase.UNKEYING: ("UNKEYING…", "#ff8f00"),
    Phase.RX_REQUESTED: ("RETURNING TO RX…", "#ff8f00"),
    Phase.FAULT: ("FAULT — click to acknowledge", "#880e4f"),
}


class PttButton(QtWidgets.QPushButton):
    """Momentary on-screen PTT that also displays the controller phase."""

    def __init__(self, controller, parent=None):
        super().__init__("PTT", parent)
        self._controller = controller
        self.setMinimumHeight(64)
        font = self.font()
        font.setPointSize(14)
        font.setBold(True)
        self.setFont(font)
        self.setFocusPolicy(QtCore.Qt.NoFocus)  # keep keyboard PTT working
        self.pressed.connect(lambda: self._on_pressed())
        self.released.connect(lambda: controller.ptt_release("button"))
        controller.phase_changed.connect(self.on_phase)
        self.on_phase(controller.phase)

    def _on_pressed(self):
        if self._controller.phase is Phase.FAULT:
            self._controller.acknowledge_fault()
        else:
            self._controller.ptt_press("button")

    def on_phase(self, phase: Phase):
        text, color = _PHASE_STYLE[phase]
        self.setText(text)
        self.setStyleSheet(
            f"QPushButton {{ background-color: {color}; color: white; "
            f"border-radius: 6px; }}")


class PttKeyFilter(QtCore.QObject):
    """Application-wide event filter mapping a configured key to PTT.

    Foot pedals that enumerate as HID keyboards (usually F13..F24) work
    out of the box. The key is ignored while a text-entry widget has focus
    so typing a password can't key the transmitter.
    """

    def __init__(self, controller, key_name: str, parent=None):
        super().__init__(parent)
        self._controller = controller
        seq = QtGui.QKeySequence(key_name)
        self._key = seq[0] if seq.count() else QtCore.Qt.Key_F13

    def eventFilter(self, obj, event):
        if event.type() not in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease):
            return False
        if event.key() != self._key or event.isAutoRepeat():
            return False
        focus = QtWidgets.QApplication.focusWidget()
        if isinstance(focus, (QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox,
                              QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
            return False
        if event.type() == QtCore.QEvent.KeyPress:
            self._controller.ptt_press("keyboard")
        else:
            self._controller.ptt_release("keyboard")
        return True
