"""Bridge a GNU Radio message port to a plain Python callback."""

import pmt
from gnuradio import gr


class msg_tap(gr.basic_block):
    """Message-only block: forwards every message on its 'in' port to
    ``callback(python_object)``.

    Used to get ptt_burst_gate 'state' messages ((tx_start . t) /
    (tx_end . nsamples) pairs) out of the flowgraph and onto the ZMQ
    status publisher.
    """

    def __init__(self, callback):
        gr.basic_block.__init__(self, name="msg_tap", in_sig=None, out_sig=None)
        self._callback = callback
        self.message_port_register_in(pmt.intern("in"))
        self.set_msg_handler(pmt.intern("in"), self._handle)

    def _handle(self, msg):
        try:
            if pmt.is_pair(msg):
                key = pmt.symbol_to_string(pmt.car(msg))
                self._callback(key, pmt.to_python(pmt.cdr(msg)))
            else:
                self._callback(str(msg), None)
        except Exception as exc:  # never let a callback kill the scheduler
            gr.log.warn(f"msg_tap callback failed: {exc}")
