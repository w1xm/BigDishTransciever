"""Hamlib NET rigctl (rigctld) server, for WSJT-X and friends.

Runs inside the UI process and drives `RadioController`, so CAT-initiated
PTT goes through exactly the same choke point as the PTT button: sequencer
gating, the 200 ms ptt_refresh that feeds the flowgraph watchdog, and the
fault paths all still apply.

Point WSJT-X at it with Rig = "Hamlib NET rigctl", Network Server =
127.0.0.1:4532, PTT method = CAT, Mode = Data/Pkt.

PTT is acknowledged optimistically: `T 1` returns RPRT 0 as soon as the
request is handed to the controller, without waiting for the sequencer to
grant the TX path. WSJT-X then starts its transmission on the slot boundary
instead of stalling; if the grant is slow the start of the transmission is
clipped (FT8's sync arrays and LDPC usually survive that), and if it is
denied nothing goes out. A denial is not something WSJT-X can see, so it is
surfaced through the UI's normal tx_denied path and logged here.

Protocol responses mirror hamlib 4.6.2's own rigctld byte for byte: get
commands return bare value lines, set commands return "RPRT 0", failures
return "RPRT <negative errno>".
"""

from __future__ import annotations

import logging
import time

from PyQt5 import QtCore, QtNetwork

log = logging.getLogger("bigdish.ui.rigctl")

DEFAULT_PORT = 4532
# How long a commanded value outranks the 1 Hz status heartbeat.
SHADOW_TTL = 2.0

# hamlib error codes we hand back
RIG_OK = 0
RIG_EINVAL = -1
RIG_ENIMPL = -4
RIG_ERJCTED = -9

# mode name <-> (sideband, tx_processing), matching ControlsPanel.MODES
MODE_MAP = {
    "USB": ("upper", "speech"),
    "LSB": ("lower", "speech"),
    "PKTUSB": ("upper", "linear"),
    "PKTLSB": ("lower", "linear"),
}
# USB|LSB|PKTUSB|PKTLSB, the modes we advertise in dump_state
MODE_MASK = 0xC0C

# Passband applied when a client selects a PKT mode without naming a width.
# WSJT-X searches out to 5 kHz of audio, so a narrower filter silently costs
# decodes at the top of its waterfall.
DIGITAL_PASSBAND = (200.0, 5000.0)


def _dump_state(low_hz: float, high_hz: float) -> str:
    """Capability blob, shaped like hamlib 4.6.2's dummy rig.

    Protocol version 1, model 1 (dummy). One RX and one TX range covering
    the radio's tuning range, our four modes, and no funcs/levels/parms —
    WSJT-X only needs freq, mode and PTT from us.
    """
    ranges = f"{low_hz:.6f} {high_hz:.6f} 0x{MODE_MASK:x}"
    lines = [
        "1",                      # protocol version
        "1",                      # rig model: dummy
        "0",                      # ITU region
        f"{ranges} -1 -1 0x1 0x0",          # rx range list
        "0 0 0 0 0 0 0",
        f"{ranges} 1 100000 0x1 0x0",       # tx range list
        "0 0 0 0 0 0 0",
        f"0x{MODE_MASK:x} 1",               # tuning steps: 1 Hz
        "0 0",
        f"0x{MODE_MASK:x} 3000",            # filters: our SSB passbands
        f"0x{MODE_MASK:x} 2700",
        f"0x{MODE_MASK:x} 2400",
        "0 0",
        "0",                      # max_rit
        "0",                      # max_xit
        "0",                      # max_ifshift
        "0",                      # announces
        "",                       # preamp list (none)
        "",                       # attenuator list (none)
        "0x0",                    # has_get_func
        "0x0",                    # has_set_func
        "0x0",                    # has_get_level
        "0x0",                    # has_set_level
        "0x0",                    # has_get_parm
        "0x0",                    # has_set_parm
        # protocol version 1 tail: key=value lines terminated by "done".
        # Without these the client blocks waiting for the rest of the blob.
        "vfo_ops=0x0",
        "ptt_type=0x1",           # RIG_PTT_RIG: PTT over CAT
        "targetable_vfo=0x0",
        "has_set_vfo=1",
        "has_get_vfo=1",
        "has_set_freq=1",
        "has_get_freq=1",
        "has_set_conf=0",
        "has_get_conf=0",
        "has_power2mW=0",
        "has_mW2power=0",
        "timeout=0",
        "done",
    ]
    return "\n".join(lines) + "\n"


class RigctlServer(QtCore.QObject):
    """TCP server speaking the rigctl protocol, one handler per connection."""

    #: emitted when a CAT client asks for something we refuse, for the UI log
    rejected = QtCore.pyqtSignal(str)

    def __init__(self, controller, port: int = DEFAULT_PORT,
                 host: str = "127.0.0.1", parent=None):
        super().__init__(parent)
        self._controller = controller
        self._server = QtNetwork.QTcpServer(self)
        self._server.newConnection.connect(self._on_connection)
        self._clients: list[QtNetwork.QTcpSocket] = []
        self._keyed_by_cat = False
        self._split = False
        self._shadow: dict[str, tuple[object, float]] = {}

        addr = QtNetwork.QHostAddress(host)
        if not self._server.listen(addr, port):
            raise RuntimeError(
                f"rigctl server cannot listen on {host}:{port}: "
                f"{self._server.errorString()}")
        log.info("rigctl server listening on %s:%d", host, port)

    @property
    def port(self) -> int:
        return int(self._server.serverPort())

    def stop(self):
        for sock in list(self._clients):
            sock.close()
        self._server.close()
        if self._keyed_by_cat:
            self._controller.ptt_release("cat")
            self._keyed_by_cat = False

    # ------------------------------------------------------------------

    def _on_connection(self):
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            self._clients.append(sock)
            sock.readyRead.connect(lambda s=sock: self._on_ready_read(s))
            sock.disconnected.connect(lambda s=sock: self._on_disconnected(s))
            log.info("rigctl client connected (%d open)", len(self._clients))
            # hamlib writes its first command (\chk_vfo) immediately on
            # connect, so bytes can already be buffered here — readyRead
            # will not fire again for them.
            if sock.bytesAvailable():
                self._on_ready_read(sock)

    def _on_disconnected(self, sock):
        if sock in self._clients:
            self._clients.remove(sock)
        sock.deleteLater()
        # A client that dies mid-transmission must not leave us keyed.
        if self._keyed_by_cat and not self._clients:
            log.warning("rigctl client vanished while keyed; unkeying")
            self._controller.ptt_release("cat")
            self._keyed_by_cat = False

    def _on_ready_read(self, sock):
        while sock.canReadLine():
            line = bytes(sock.readLine()).decode(errors="replace").strip()
            if not line:
                continue
            reply = self._handle(line)
            if reply is None:  # quit
                sock.close()
                return
            sock.write(reply.encode())
            sock.flush()

    # ------------------------------------------------------------------

    def _handle(self, line: str) -> str | None:
        parts = line.split()
        cmd, args = parts[0], parts[1:]
        handler = _HANDLERS.get(cmd)
        if handler is None:
            log.debug("rigctl: unsupported command %r", line)
            return _rprt(RIG_ENIMPL)
        try:
            return handler(self, args)
        except (ValueError, IndexError, KeyError) as exc:
            log.warning("rigctl: bad command %r (%s)", line, exc)
            return _rprt(RIG_EINVAL)

    # -- getters -------------------------------------------------------

    def _state(self) -> dict:
        """Flowgraph state, with recently commanded values laid over it.

        The heartbeat is 1 Hz, so a client that sets a frequency and reads it
        straight back would see the old one and conclude the rig ignored it.
        Shadow entries expire after SHADOW_TTL so a rejected command (or a
        change made from the UI) corrects itself within a couple of beats.
        """
        state = dict(self._controller.last_state or {})
        now = time.monotonic()
        for key, (value, expiry) in list(self._shadow.items()):
            if now >= expiry:
                del self._shadow[key]
            else:
                state[key] = value
        return state

    def _shadow_set(self, **values):
        expiry = time.monotonic() + SHADOW_TTL
        for key, value in values.items():
            self._shadow[key] = (value, expiry)

    def _get_freq(self, _args):
        return f"{int(round(self._state().get('dial_freq', 0.0)))}\n"

    def _get_mode(self, _args):
        state = self._state()
        pair = (state.get("sideband", "upper"), state.get("tx_processing", "speech"))
        name = next((n for n, p in MODE_MAP.items() if p == pair), "USB")
        width = int(round(state.get("ssb_high_cutoff", 3000.0)
                          - state.get("ssb_low_cutoff", 0.0)))
        return f"{name}\n{width}\n"

    def _get_ptt(self, _args):
        # the state we were asked for, not the state the sequencer has
        # reached: a client that keys and is told "0" back would conclude
        # the rig is broken and abort its transmission
        return f"{1 if self._keyed_by_cat else 0}\n"

    def _get_vfo(self, _args):
        return "VFOA\n"

    def _get_split(self, _args):
        return f"{1 if self._split else 0}\nVFOA\n"

    def _get_powerstat(self, _args):
        return "1\n"

    def _chk_vfo(self, _args):
        return "0\n"

    def _dump_state_cmd(self, _args):
        lo, hi = 50e6, 6000e6
        return _dump_state(lo, hi)

    def _quit(self, _args):
        return None

    # -- setters -------------------------------------------------------

    def _set_freq(self, args):
        hz = float(args[0])
        if self._keyed_by_cat:
            self._reject("CAT tried to retune while keyed")
            return _rprt(RIG_ERJCTED)
        self._controller.set_dial_freq(hz)
        self._shadow_set(dial_freq=hz)
        return _rprt(RIG_OK)

    def _set_mode(self, args):
        name = args[0].upper()
        if name not in MODE_MAP:
            self._reject(f"CAT asked for unsupported mode {name}")
            return _rprt(RIG_EINVAL)
        sideband, processing = MODE_MAP[name]
        self._controller.set_param("sideband", sideband)
        self._controller.set_param("tx_processing", processing)
        self._shadow_set(sideband=sideband, tx_processing=processing)
        # A passband of 0 means "rig default": for the digital modes that is
        # the full width WSJT-X can decode, not whatever the voice filter was
        # left on. A width the client names explicitly is honoured, keeping
        # the low edge where it is and moving the high edge.
        width = int(args[1]) if len(args) > 1 else 0
        if width > 0:
            low = float(self._state().get("ssb_low_cutoff", DIGITAL_PASSBAND[0]))
            edges = (low, low + width)
        elif processing == "linear":
            edges = DIGITAL_PASSBAND
        else:
            edges = None
        if edges:
            self._controller.set_ssb_cutoffs(*edges)
            self._shadow_set(ssb_low_cutoff=edges[0], ssb_high_cutoff=edges[1])
        return _rprt(RIG_OK)

    def _set_ptt(self, args):
        key = args[0] not in ("0", "0\n")
        if key and not self._keyed_by_cat:
            self._controller.ptt_press("cat")
            self._keyed_by_cat = True
        elif not key and self._keyed_by_cat:
            self._controller.ptt_release("cat")
            self._keyed_by_cat = False
        return _rprt(RIG_OK)

    def _set_vfo(self, _args):
        return _rprt(RIG_OK)

    def _set_split(self, args):
        self._split = args[0] != "0"
        return _rprt(RIG_OK)

    def _reject(self, message: str):
        log.warning("rigctl: %s", message)
        self.rejected.emit(message)


def _rprt(code: int) -> str:
    return f"RPRT {code}\n"


_HANDLERS = {
    "f": RigctlServer._get_freq,
    "F": RigctlServer._set_freq,
    "m": RigctlServer._get_mode,
    "M": RigctlServer._set_mode,
    "t": RigctlServer._get_ptt,
    "T": RigctlServer._set_ptt,
    "v": RigctlServer._get_vfo,
    "V": RigctlServer._set_vfo,
    "s": RigctlServer._get_split,
    "S": RigctlServer._set_split,
    "q": RigctlServer._quit,
    "Q": RigctlServer._quit,
    "\\dump_state": RigctlServer._dump_state_cmd,
    "\\chk_vfo": RigctlServer._chk_vfo,
    "\\get_powerstat": RigctlServer._get_powerstat,
}
