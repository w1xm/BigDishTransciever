#!/usr/bin/env python3
"""Automated UI smoke test (offscreen Qt) against a running sim flowgraph.

Bench mode: build the full window, then script the controller:
  t=2.0s  press PTT      -> expect KEYED, flowgraph ptt=true
  t=4.0s  release PTT    -> expect RX_IDLE, flowgraph ptt=false, tx_end seen
  t=5.0s  check fft frames arrived and status heartbeats seen
Exit code 0 on success.

Usage: QT_QPA_PLATFORM=offscreen python scripts/ui_smoke_test.py
"""

import os
import sys
import pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from PyQt5 import QtCore, QtWidgets  # noqa: E402

from bigdish_ssb.config import load_config  # noqa: E402
from bigdish_ssb.ui.radio_controller import Phase, RadioController  # noqa: E402
from bigdish_ssb.ui.zmq_link import ZmqRadioLink  # noqa: E402
from bigdish_ssb.ui.main_window import MainWindow  # noqa: E402

failures = []
observations = {"fft": 0, "status": 0, "tx_end": 0, "phases": []}


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    cfg = load_config()
    app = QtWidgets.QApplication(sys.argv)

    link = ZmqRadioLink(cfg)
    controller = RadioController(cfg, link, sequencer=None, bench_mode=True)
    win = MainWindow(cfg, controller, sequencer_panel=None)

    link.fft_frame.connect(lambda f: observations.__setitem__(
        "fft", observations["fft"] + 1))
    link.status_received.connect(lambda s: observations.__setitem__(
        "status", observations["status"] + 1))
    link.burst_received.connect(
        lambda b: observations.__setitem__("tx_end", observations["tx_end"] + 1)
        if b.get("event") == "tx_end" else None)
    controller.phase_changed.connect(
        lambda p: observations["phases"].append(p))

    link.start()
    win.show()

    def t_press():
        check("alive before press", link.alive)
        controller.ptt_press("button")

    def t_check_keyed():
        check("phase KEYED", controller.phase is Phase.KEYED,
              str(controller.phase))
        check("flowgraph ptt on", controller.last_state.get("ptt") is True,
              str(controller.last_state.get("ptt")))

    def t_release():
        controller.ptt_release("button")

    def t_check_idle():
        check("phase RX_IDLE after release", controller.phase is Phase.RX_IDLE,
              str(controller.phase))
        check("tx_end observed", observations["tx_end"] >= 1,
              str(observations["tx_end"]))

    def t_finish():
        check("status heartbeats", observations["status"] >= 2,
              str(observations["status"]))
        check("fft frames", observations["fft"] >= 10, str(observations["fft"]))
        check("phase sequence", observations["phases"][:3] == [
            Phase.KEYED, Phase.UNKEYING, Phase.RX_IDLE],
            str(observations["phases"]))
        app.quit()

    QtCore.QTimer.singleShot(2500, t_press)
    QtCore.QTimer.singleShot(3500, t_check_keyed)
    QtCore.QTimer.singleShot(4500, t_release)
    QtCore.QTimer.singleShot(6000, t_check_idle)
    QtCore.QTimer.singleShot(7000, t_finish)
    QtCore.QTimer.singleShot(15000, lambda: (check("timeout", False), app.quit()))

    app.exec_()
    link.stop()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
