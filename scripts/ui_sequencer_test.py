#!/usr/bin/env python3
"""Full sequencer-integration test: UI stack vs mock sequencer + sim flowgraph.

Prereqs already running:
  python -m bigdish_ssb.flowgraph --sim
  python BigDish_Sequencing/server/ws_server.py --mock --port 8799 --users <file>

Scenarios:
  1. connect/auth/init through SequencerManager
  2. PTT press -> TX_REQUESTED -> KEYED only after tx_inhibit clears;
     flowgraph actually keyed
  3. release -> radio unkeys (tx_end) BEFORE the dish leaves TX path
  4. press while not initialized -> denied, radio never keyed
  5. eviction by a second client mid-TX -> emergency unkey + FAULT

Usage:
  QT_QPA_PLATFORM=offscreen python scripts/ui_sequencer_test.py ws://127.0.0.1:8799
"""

import os
import sys
import time
import threading
import pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from PyQt5 import QtCore, QtWidgets  # noqa: E402

from bigdish_ssb.config import load_config  # noqa: E402
from bigdish_ssb.ui.radio_controller import Phase, RadioController  # noqa: E402
from bigdish_ssb.ui.sequencer_manager import SequencerManager  # noqa: E402
from bigdish_ssb.ui.zmq_link import ZmqRadioLink  # noqa: E402

URI = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:8799"
USER, PASSWORD = "test", "test1234"

failures = []
log_t0 = time.monotonic()


def check(name, ok, detail=""):
    print(f"[{time.monotonic()-log_t0:6.1f}] {'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    cfg = load_config()
    cfg.sequencer.uri = URI
    app = QtWidgets.QApplication(sys.argv)

    link = ZmqRadioLink(cfg)
    manager = SequencerManager(cfg)
    controller = RadioController(cfg, link, sequencer=manager, bench_mode=False)
    link.start()

    events = {"faults": [], "denied": [], "tx_end_at": None, "rx_path_at": None,
              "keyed_at": None, "tx_inhibit_cleared_at": None}

    controller.fault_raised.connect(lambda r: events["faults"].append(r))
    controller.tx_denied.connect(lambda r: events["denied"].append(r))

    def on_burst(b):
        if b.get("event") == "tx_end":
            events["tx_end_at"] = time.monotonic()
    link.burst_received.connect(on_burst)

    def on_rf_path(path, inhibit):
        if int(path) == 1 and events["rx_path_at"] is None \
                and events["keyed_at"] is not None:
            events["rx_path_at"] = time.monotonic()
        if not inhibit and events["tx_inhibit_cleared_at"] is None:
            events["tx_inhibit_cleared_at"] = time.monotonic()
    manager.rf_path_changed.connect(on_rf_path)

    def on_phase(p):
        if p is Phase.KEYED and events["keyed_at"] is None:
            events["keyed_at"] = time.monotonic()
    controller.phase_changed.connect(on_phase)

    RFPath = manager.RFPath

    steps = []

    def step(delay_ms):
        """Decorator: run this function delay_ms after the previous step fires."""
        def deco(fn):
            steps.append((delay_ms, fn))
            return fn
        return deco

    def run_steps(i=0):
        if i >= len(steps):
            return
        delay, fn = steps[i]
        def wrapped():
            fn()
            run_steps(i + 1)
        QtCore.QTimer.singleShot(delay, wrapped)

    # ---------------- scenario 1: connect / auth / init ----------------

    @step(2000)
    def s_connect():
        check("flowgraph alive", link.alive)
        manager.connect_and_auth(URI, USER, PASSWORD)

    done_flags = {}

    def on_action(name, ok, detail):
        done_flags[name] = (ok, detail)
        if name == "connect" and ok:
            manager.init()  # throttled ~10 s client-side; that's expected
        if name == "connect" and not ok:
            check("connect/auth", False, detail)
            app.quit()
    manager.action_finished.connect(on_action)

    @step(16000)  # connect + throttle + init
    def s_check_init():
        check("connect/auth ok", done_flags.get("connect", (False, "?"))[0],
              str(done_flags.get("connect")))
        check("init ok", done_flags.get("init", (False, "?"))[0],
              str(done_flags.get("init")))
        check("initialized", manager.initialized)
        check("dish in RX right after init", manager.client.rf_path is RFPath.RX,
              str(manager.client.rf_path))
        check("phase RX_IDLE", controller.phase is Phase.RX_IDLE,
              str(controller.phase))

    # ---------------- scenario 2: PTT through the sequencer ----------------

    @step(500)
    def s_press():
        controller.ptt_press("test")
        check("phase TX_REQUESTED immediately",
              controller.phase is Phase.TX_REQUESTED, str(controller.phase))

    @step(3000)
    def s_check_keyed():
        check("phase KEYED", controller.phase is Phase.KEYED, str(controller.phase))
        check("flowgraph keyed", controller.last_state.get("ptt") is True)
        check("sequencer tx_ok", manager.tx_ok)
        ok_order = (events["tx_inhibit_cleared_at"] is not None
                    and events["keyed_at"] is not None
                    and events["tx_inhibit_cleared_at"] <= events["keyed_at"])
        check("keyed only after inhibit cleared", ok_order,
              f"cleared={events['tx_inhibit_cleared_at']} keyed={events['keyed_at']}")

    # ---------------- scenario 3: release ordering ----------------

    @step(1000)
    def s_release():
        controller.ptt_release("test")

    @step(5000)
    def s_check_release():
        check("phase RX_IDLE after release", controller.phase is Phase.RX_IDLE,
              str(controller.phase))
        check("flowgraph unkeyed", controller.last_state.get("ptt") is False)
        check("dish in RX", manager.client.rf_path is RFPath.RX,
              str(manager.client.rf_path))
        ok_order = (events["tx_end_at"] is not None
                    and events["rx_path_at"] is not None
                    and events["tx_end_at"] <= events["rx_path_at"])
        check("RF stopped before dish left TX", ok_order,
              f"tx_end={events['tx_end_at']} rx_path={events['rx_path_at']}")

    # ---------------- scenario 4: press without control ----------------

    @step(500)
    def s_release_control():
        manager.release_control()

    @step(4000)
    def s_press_denied():
        check("not initialized", not manager.initialized)
        n_before = len(events["denied"])
        controller.ptt_press("test2")
        controller.ptt_release("test2")
        QtCore.QTimer.singleShot(300, lambda: check(
            "press denied without control", len(events["denied"]) > n_before,
            str(events["denied"])))

    # ---------------- scenario 5: eviction mid-TX ----------------

    @step(12000)  # re-init (throttled again after demote)
    def s_reinit():
        manager.init()

    @step(14000)
    def s_press_again():
        check("re-initialized", manager.initialized)
        controller.ptt_press("test")

    @step(3000)
    def s_evict():
        check("keyed before eviction", controller.phase is Phase.KEYED,
              str(controller.phase))

        def evictor():
            mod = sys.modules["sequencer_client"]
            b = mod.SequencerClient(URI, USER, PASSWORD)
            b.connect()
            b.auth()
            b.init(kick_others=True, timeout=20)
            time.sleep(1)
            b.close()
        threading.Thread(target=evictor, daemon=True).start()

    @step(8000)
    def s_check_evicted():
        check("fault raised on eviction", len(events["faults"]) >= 1,
              str(events["faults"]))
        check("phase FAULT", controller.phase is Phase.FAULT, str(controller.phase))
        check("flowgraph unkeyed after eviction",
              controller.last_state.get("ptt") is False)
        app.quit()

    run_steps()
    QtCore.QTimer.singleShot(90000, lambda: (check("global timeout", False),
                                             app.quit()))
    app.exec_()
    link.stop()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
