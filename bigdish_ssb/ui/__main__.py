"""Entry point: python -m bigdish_ssb.ui [--no-sequencer] [--config PATH]"""

import argparse
import logging
import signal
import sys

from PyQt5 import QtCore, QtWidgets

from bigdish_ssb.config import load_config
from bigdish_ssb.ui.radio_controller import RadioController
from bigdish_ssb.ui.zmq_link import ZmqRadioLink


def main():
    parser = argparse.ArgumentParser(description="BigDish SSB operator UI")
    parser.add_argument("--no-sequencer", action="store_true",
                        help="BENCH MODE: PTT keys the radio directly, "
                             "without dish sequencing. Never use on the dish.")
    parser.add_argument("--config", default=None, help="path to TOML config")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s")

    cfg = load_config(args.config)

    app = QtWidgets.QApplication(sys.argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    link = ZmqRadioLink(cfg)

    sequencer = None
    seq_panel = None
    if not args.no_sequencer:
        from bigdish_ssb.ui.sequencer_manager import SequencerManager
        from bigdish_ssb.ui.sequencer_panel import SequencerPanel
        sequencer = SequencerManager(cfg)
        seq_panel = SequencerPanel(cfg, sequencer)

    controller = RadioController(cfg, link, sequencer=sequencer,
                                 bench_mode=args.no_sequencer)

    from bigdish_ssb.ui.main_window import MainWindow
    win = MainWindow(cfg, controller, sequencer_panel=seq_panel)

    link.start()
    win.show()

    rc = app.exec_()
    # unkey on the way out no matter what state we're in
    controller.emergency_unkey("UI exiting")
    QtCore.QThread.msleep(150)  # give the urgent ptt-off a chance to flush
    link.stop()
    return rc


if __name__ == "__main__":
    sys.exit(main())
