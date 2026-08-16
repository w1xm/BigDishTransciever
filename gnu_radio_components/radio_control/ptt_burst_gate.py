#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ptt_burst_gate — boolean PTT -> timed USRP transmit bursts.

Turns an asynchronous boolean "key down / key up" signal into a properly
tagged burst stream for ``uhd_usrp_sink``, so that a USRP with a shared
TX/RX port (X300 + UBX/SBX/CBX etc.) drives its internal ATR state machine
correctly for half-duplex operation.

Tags emitted (the three keys gr-uhd's usrp_sink consumes):

    tx_sob   pmt.PMT_T                       on the first sample of a burst
    tx_time  (uint64 full_secs, double frac) on the first sample of a burst
    tx_eob   pmt.PMT_T                       on the LAST sample of a burst

Design notes
------------
* Between bursts the block produces **zero items**. This is essential: if a
  gate passes samples through while unkeyed, usrp_sink transmits them as an
  untagged continuous stream and the ATR never returns to the RX state.
* ``tx_time`` is always emitted, set to device time + ``time_margin``. This
  keeps you on the documented timed-burst code path rather than relying on
  untimed-burst behaviour, which the GNU Radio header docs and wiki describe
  inconsistently. Effectively still "ASAP" from the operator's point of view.
  The timestamp is computed when the first burst sample is produced, not at
  key-down, so upstream wake-up latency (a real-time audio source delivering
  its first samples an audio period after key-down) cannot make the burst
  late; ``time_margin`` only has to cover the host-to-device path.
* End-of-burst is carried on a short, self-generated tail so that closing a
  burst never depends on upstream continuing to deliver samples. A stalled
  modulator cannot leave the radio keyed.
* ``max_burst_secs`` is a dead-man timer: the burst is closed unconditionally
  after that many samples even if PTT is still asserted.

Control interface
-----------------
* Message port ``ptt`` accepts:
      pmt.PMT_T / pmt.PMT_F                  -> key down / key up
      pmt.from_long(0|1)                     -> key up / key down
      pmt.cons(pmt.PMT_T, pmt.from_double(t))-> key down at absolute device
                                                time t (seconds), bypassing
                                                the time_margin logic
* Method ``set_ptt(bool, at_time=None)`` for direct calls (GRC callback,
  QT toggle, or an external FSM holding a reference to the flowgraph).
* Message port ``state`` publishes:
      (tx_start . <double scheduled start time>)
      (tx_end   . <uint64 burst length in samples>)
"""

import threading
import time
import sys

import numpy as np
import pmt
from gnuradio import gr

_IDLE, _ACTIVE, _CLOSING = 0, 1, 2


class ptt_burst_gate(gr.basic_block):

    def __init__(self,
                 usrp_sink=None,
                 samp_rate=1e6,
                 time_margin=10e-3,
                 ramp_len=0,
                 idle_mode="drop",
                 max_burst_secs=0.0):
        """
        usrp_sink       reference to the uhd.usrp_sink object, used only for
                        get_time_now(). If None, host time.time() is used,
                        which is only correct if the device clock has been
                        set to the host/UTC epoch.
        samp_rate       sample rate, used only to convert max_burst_secs.
        time_margin     seconds added to device-now for the scheduled burst
                        start. Too small -> UHD 'L' (late) errors; too large
                        -> needless keying latency. Start ~10 ms, measure down.
        ramp_len        length in samples of a raised-cosine amplitude taper
                        applied at key-up and key-down. 0 disables (EOB then
                        rides on a single appended zero sample).
        idle_mode       "block" -> back-pressure upstream while unkeyed.
                        "drop"  -> consume and discard while unkeyed, for
                                   free-running upstream sources (e.g. audio).
        max_burst_secs  dead-man timeout; 0 disables.
        """
        gr.basic_block.__init__(
            self,
            name="ptt_burst_gate",
            in_sig=[np.complex64],
            out_sig=[np.complex64],
        )

        self._usrp = usrp_sink
        self._samp_rate = float(samp_rate)
        self._margin = float(time_margin)
        self._ramp_len = int(ramp_len)
        self._idle_drop = (str(idle_mode).lower() == "drop")
        self._max_burst = int(max_burst_secs * self._samp_rate) if max_burst_secs > 0 else 0
        self._idle_poll = 2e-3

        L = self._ramp_len
        if L > 1:
            k = np.arange(L, dtype=np.float32)
            self._w_up = (0.5 * (1.0 - np.cos(np.pi * k / (L - 1)))).astype(np.float32)
            self._w_dn = (0.5 * (1.0 + np.cos(np.pi * k / (L - 1)))).astype(np.float32)
        else:
            self._w_up = None
            self._w_dn = None

        self._lock = threading.Lock()
        self._ptt = False
        self._req_time = None

        self._state = _IDLE
        self._pending_sob = False
        self._req_at = None
        self._t0 = (0, 0.0)
        self._ramp_pos = 0
        self._burst_len = 0
        self._tail = None
        self._tail_pos = 0
        self._last = np.complex64(0)

        self.message_port_register_in(pmt.intern("ptt"))
        self.set_msg_handler(pmt.intern("ptt"), self._handle_ptt)
        self.message_port_register_out(pmt.intern("state"))

    # ------------------------------------------------------------------
    # control
    # ------------------------------------------------------------------

    def set_usrp(self, usrp_sink):
        """Late-bind the USRP sink handle (see GRC snippet note in README)."""
        self._usrp = usrp_sink

    def set_ptt(self, key, at_time=None):
        with self._lock:
            self._ptt = bool(key)
            if key:
                self._req_time = at_time

    def _handle_ptt(self, msg):
        at = None
        if pmt.is_bool(msg):
            key = pmt.to_bool(msg)
        elif pmt.is_integer(msg):
            key = bool(pmt.to_long(msg))
        elif pmt.is_pair(msg) and pmt.is_bool(pmt.car(msg)):
            key = pmt.to_bool(pmt.car(msg))
            cdr = pmt.cdr(msg)
            if pmt.is_real(cdr):
                at = pmt.to_double(cdr)
        else:
            print("ptt_burst_gate: unrecognised PTT message, ignored")
            return
        self.set_ptt(key, at)

    # ------------------------------------------------------------------
    # timing / tagging helpers
    # ------------------------------------------------------------------

    def _device_time(self):
        """Return (full_secs, frac_secs) without going through a float."""
        if self._usrp is not None:
            ts = self._usrp.get_time_now()
            return int(ts.get_full_secs()), float(ts.get_frac_secs())
        t = time.time()
        f = int(t)
        return f, t - f

    def _open_burst(self, at_time):
        self._req_at = at_time
        self._pending_sob = True
        self._ramp_pos = 0
        self._burst_len = 0

    def _emit_sob(self):
        # Stamp the burst start NOW — when the first sample actually exists —
        # not at key-down. A real-time-paced modulator (e.g. mic audio) can
        # take an audio period to deliver its first samples after key-down;
        # a tx_time computed back then would already be stale, making every
        # packet of the burst late at the radio.
        if self._req_at is not None:
            full = int(np.floor(self._req_at))
            frac = float(self._req_at) - full
        else:
            full, frac = self._device_time()
            frac += self._margin
            while frac >= 1.0:
                frac -= 1.0
                full += 1
        self._t0 = (full, frac)
        off = self.nitems_written(0)
        self.add_item_tag(0, off, pmt.intern("tx_sob"), pmt.PMT_T)
        self.add_item_tag(0, off, pmt.intern("tx_time"),
                          pmt.make_tuple(pmt.from_uint64(full),
                                         pmt.from_double(frac)))
        self._pending_sob = False
        self.message_port_pub(
            pmt.intern("state"),
            pmt.cons(pmt.intern("tx_start"), pmt.from_double(full + frac)))

    def _begin_tail(self):
        if self._w_dn is not None:
            self._tail = (self._last * self._w_dn).astype(np.complex64)
        else:
            self._tail = np.zeros(1, dtype=np.complex64)
        self._tail_pos = 0

    def _close_burst(self):
        self._state = _IDLE
        self._tail = None
        self._tail_pos = 0
        self._last = np.complex64(0)
        with self._lock:
            self._req_time = None
        self.message_port_pub(
            pmt.intern("state"),
            pmt.cons(pmt.intern("tx_end"), pmt.from_uint64(int(self._burst_len))))

    # ------------------------------------------------------------------
    # scheduler interface
    # ------------------------------------------------------------------

    def forecast(self, noutput_items, ninputs):
        # Only the ACTIVE state needs input; IDLE and CLOSING must be able to
        # run with an empty (or stalled) upstream.
        need = noutput_items if self._state == _ACTIVE else 0
        try:
            n = len(ninputs)            # pre-3.8: mutable sequence, filled in place
        except TypeError:
            return [need] * int(ninputs)  # 3.8+: integer port count, return a list
        for i in range(n):
            ninputs[i] = need
        return ninputs

    def general_work(self, input_items, output_items):
        inp = input_items[0]
        out = output_items[0]
        nin = len(inp)
        nout = len(out)

        with self._lock:
            ptt = self._ptt
            req_time = self._req_time

        # ---------------- IDLE ----------------
        if self._state == _IDLE:
            if not ptt:
                if self._idle_drop and nin > 0:
                    self.consume(0, nin)
                    return 0
                time.sleep(self._idle_poll)
                return 0
            self._open_burst(req_time)
            self._state = _ACTIVE

        # ---------------- ACTIVE ----------------
        if self._state == _ACTIVE:
            timed_out = bool(self._max_burst) and self._burst_len >= self._max_burst
            if ptt and not timed_out:
                n = min(nin, nout)
                if self._max_burst:
                    n = min(n, self._max_burst - self._burst_len)
                if n <= 0:
                    time.sleep(self._idle_poll)
                    return 0

                buf = inp[:n].astype(np.complex64, copy=True)

                if self._w_up is not None and self._ramp_pos < self._ramp_len:
                    m = min(n, self._ramp_len - self._ramp_pos)
                    buf[:m] *= self._w_up[self._ramp_pos:self._ramp_pos + m]
                    self._ramp_pos += m

                if self._pending_sob:
                    self._emit_sob()

                out[:n] = buf
                self._last = buf[-1]
                self._burst_len += n
                self.consume(0, n)
                return n

            if timed_out:
                print("ptt_burst_gate: max_burst_secs exceeded, forcing EOB")
            self._begin_tail()
            self._state = _CLOSING

        # ---------------- CLOSING ----------------
        if self._state == _CLOSING:
            remaining = len(self._tail) - self._tail_pos
            n = min(remaining, nout)
            if n <= 0:
                return 0

            # Degenerate case: keyed and unkeyed before any sample flowed.
            # Still emit SOB so the burst is well-formed.
            if self._pending_sob:
                self._emit_sob()

            out[:n] = self._tail[self._tail_pos:self._tail_pos + n]
            self._tail_pos += n
            self._burst_len += n

            if self._tail_pos >= len(self._tail):
                self.add_item_tag(0,
                                  self.nitems_written(0) + n - 1,
                                  pmt.intern("tx_eob"),
                                  pmt.PMT_T)
                self._close_burst()
            return n

        return 0
