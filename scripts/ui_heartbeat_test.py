#!/usr/bin/env python3
"""Verify the UI reacts to flowgraph death: keyed -> fault + unkey, PTT disabled.

Kills the flowgraph process itself (pass its PID), so run as:
  python -m bigdish_ssb.flowgraph --sim &  then
  QT_QPA_PLATFORM=offscreen python scripts/ui_heartbeat_test.py <fg_pid>
"""

import os
import signal
import sys
import pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from PyQt5 import QtCore, QtWidgets  # noqa: E402

from bigdish_ssb.config import load_config  # noqa: E402
from bigdish_ssb.ui.radio_controller import Phase, RadioController  # noqa: E402
from bigdish_ssb.ui.zmq_link import ZmqRadioLink  # noqa: E402

failures = []
faults = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    fg_pid = int(sys.argv[1])
    cfg = load_config()
    app = QtWidgets.QApplication(sys.argv)
    link = ZmqRadioLink(cfg)
    controller = RadioController(cfg, link, sequencer=None, bench_mode=True)
    controller.fault_raised.connect(lambda r: faults.append(r))
    link.start()

    def t_press():
        check("alive", link.alive)
        controller.ptt_press("button")

    def t_kill():
        check("keyed before kill", controller.phase is Phase.KEYED)
        os.kill(fg_pid, signal.SIGKILL)

    def t_verify():
        check("fault raised on heartbeat loss", len(faults) == 1, str(faults))
        check("phase FAULT", controller.phase is Phase.FAULT,
              str(controller.phase))
        check("link dead", not link.alive)
        # acknowledging with a dead flowgraph must land in DISABLED, not RX_IDLE
        controller.acknowledge_fault()
        check("disabled after ack", controller.phase is Phase.DISABLED,
              str(controller.phase))
        app.quit()

    QtCore.QTimer.singleShot(2500, t_press)
    QtCore.QTimer.singleShot(3500, t_kill)
    QtCore.QTimer.singleShot(8500, t_verify)  # > ALIVE_TIMEOUT_S after kill
    QtCore.QTimer.singleShot(15000, lambda: (check("timeout", False), app.quit()))

    app.exec_()
    link.stop()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
