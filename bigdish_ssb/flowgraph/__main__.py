"""Entry point: python -m bigdish_ssb.flowgraph [--sim] [--config PATH]"""

import argparse
import logging
import signal
import sys
import threading

import zmq

from bigdish_ssb.config import load_config
from bigdish_ssb.flowgraph.server import ControlServer, StatusPublisher
from bigdish_ssb.flowgraph.top_block import SSBTransceiver


def main():
    parser = argparse.ArgumentParser(description="BigDish SSB headless flowgraph")
    parser.add_argument("--sim", action="store_true",
                        help="software loopback instead of the USRP")
    parser.add_argument("--config", default=None, help="path to TOML config")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger("bigdish.flowgraph")

    cfg = load_config(args.config)
    log.info("building top block (sim=%s)", args.sim)
    tb = SSBTransceiver(cfg, sim=args.sim)

    ctx = zmq.Context.instance()
    publisher = StatusPublisher(ctx, cfg.zmq.status, tb)
    tb.set_burst_callback(lambda payload: publisher.publish("burst", payload))
    control = ControlServer(ctx, cfg.zmq.control, tb, publisher)

    quitting = threading.Event()

    def shutdown(signum, frame):
        log.info("signal %s: unkeying and shutting down", signum)
        quitting.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    publisher.start()
    control.start()
    tb.start()
    tb.verify_audio_routing()
    log.info("flowgraph running; control=%s status=%s fft=%s",
             cfg.zmq.control, cfg.zmq.status, cfg.zmq.fft)

    try:
        while not quitting.is_set():
            quitting.wait(0.2)
    finally:
        # unkey before anything else so RF stops even if teardown hangs
        tb.set_ptt(False)
        control.stop()
        publisher.stop()
        tb.stop()
        tb.wait()
        tb.virtual_audio.stop()
        control.join(timeout=2)
        publisher.join(timeout=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
