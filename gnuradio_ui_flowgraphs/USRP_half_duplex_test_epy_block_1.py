import pmt
from gnuradio import gr

class blk(gr.sync_block):
    """Normalise a QT GUI toggle's output into PTT booleans."""

    def __init__(self, invert=False):
        gr.sync_block.__init__(self, name="PTT Normaliser",
                               in_sig=None, out_sig=None)
        self.invert = invert
        self.message_port_register_in(pmt.intern("in"))
        self.message_port_register_out(pmt.intern("ptt"))
        self.set_msg_handler(pmt.intern("in"), self.handle)

    def handle(self, msg):
        v = pmt.cdr(msg) if pmt.is_pair(msg) else msg
        if pmt.is_bool(v):
            key = pmt.to_bool(v)
        elif pmt.is_integer(v):
            key = bool(pmt.to_long(v))
        elif pmt.is_real(v):
            key = pmt.to_double(v) != 0.0
        elif pmt.is_symbol(v):
            key = pmt.symbol_to_string(v).strip().lower() in ("1", "t", "true", "on", "tx")
        else:
            return
        self.message_port_pub(pmt.intern("ptt"),
                              pmt.PMT_F if (key ^ (not self.invert)) else pmt.PMT_T)

    def work(self, input_items, output_items):
        return 0