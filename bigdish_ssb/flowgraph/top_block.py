"""Headless SSB transceiver top block.

TX:  mic (pipewire) -> mic gain -> [AGC, speech only] -> limiter -> mod (48k)
     -> rational resampler (audio -> RF rate) -> +offset mixer -> tx drive
     -> ptt_burst_gate -> USRP sink (tagged bursts drive the X300 ATR)

RX:  USRP source -> -offset mixer -> rational resampler (RF -> audio rate)
     -> Weaver SSB demod -> AF gain -> speaker (pipewire)

The resampler ratio is derived at startup from [usrp] samp_rate and [audio]
samp_rate (625/24 for the default 1.25 Msps / 48 kHz pair). Rates the radio
cannot produce, or that would need an unreasonably large polyphase filter,
are rejected with usable alternatives — see resampler_ratio().

FFT: USRP source -> 2048-pt log-magnitude frames -> zeromq pub (raw float32)

``sim=True`` replaces the USRP with a software loopback (noise + the gated
TX baseband) so the whole application can run with no hardware. The burst
gate still runs (into a null sink) so PTT/burst/watchdog behaviour is
identical to the real thing.
"""

from __future__ import annotations

import logging
import math
import pathlib
import sys
import threading
import time
from fractions import Fraction

log = logging.getLogger("bigdish.flowgraph")

import numpy as np
from gnuradio import analog, audio, blocks, fft, filter as grfilter, gr, zeromq
from gnuradio.fft import window

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from gnu_radio_components.radio_control import ptt_burst_gate

from bigdish_ssb import audio_devices
from bigdish_ssb.config import Config
from bigdish_ssb.flowgraph.Weaver_SSB_demod import Weaver_SSB_demod
from bigdish_ssb.flowgraph.Weaver_SSB_mod import Weaver_SSB_mod
from bigdish_ssb.flowgraph.msg_tap import msg_tap
from bigdish_ssb.virtual_audio import VirtualAudio, ensure_routed

# The audio <-> RF resampling ratio is derived from the configured rates at
# startup (48 kHz <-> 1.25 Msps, the pair proven in
# 1296_forced_rx_with_48KHz_audio.grc, gives the historical 625/24).
#
# rational_resampler builds an `interp`-branch polyphase filter, so the
# numerator is a direct cost: 625 is cheap, but a rate whose ratio to the
# audio rate doesn't reduce (1.111 Msps / 48 kHz -> 1111000/48000) yields a
# five-digit numerator and a graph that never finishes building.
MAX_RESAMP_INTERP = 4096
# X300 with the stock clock: every RF rate it can produce is this over an
# integer. Used to validate config and suggest alternatives; with hardware
# present the device's own master clock and rate readback are authoritative.
X300_MASTER_CLOCK = 200e6
MAX_USRP_HALFBAND = 1024  # largest DDC/DUC ratio the X300 offers
# LO offset as a fraction of the sample rate: pushes the LO (and with it the
# DC spike and TX LO leakage) outside the passband. Scales with samp_rate,
# so it stays clear of the band whatever rate is configured.
LO_OFFSET_FRACTION = 0.6


def _ratio_or_none(rf_rate: float, af_rate: int):
    """(interp, decim) for af_rate -> rf_rate, or None if unusable."""
    if abs(rf_rate - round(rf_rate)) > 1e-3:
        return None
    ratio = Fraction(int(round(rf_rate)), int(af_rate))
    if ratio.numerator > MAX_RESAMP_INTERP:
        return None
    return ratio.numerator, ratio.denominator


def usable_samp_rates(af_rate: int, master_clock: float = X300_MASTER_CLOCK):
    """RF rates the radio can produce that also resample sanely to audio."""
    rates = []
    for n in range(1, MAX_USRP_HALFBAND + 1):
        rate = master_clock / n
        if rate == int(rate) and _ratio_or_none(rate, af_rate):
            rates.append(rate)
    return rates


def _suggest(target: float, af_rate: int, master_clock: float, count: int = 4) -> str:
    rates = sorted(usable_samp_rates(af_rate, master_clock),
                   key=lambda r: abs(r - target))[:count]
    return ", ".join(f"{r / 1e6:g} Msps" for r in sorted(rates)) or "(none)"


def resampler_ratio(rf_rate: float, af_rate: int,
                    master_clock: float = X300_MASTER_CLOCK) -> tuple[int, int]:
    """Validate an RF rate against radio + resampler limits, return the ratio.

    Returns (interp, decim) for the TX direction (audio -> RF); the RX
    resampler uses the same pair swapped. Raises ValueError with concrete
    alternatives rather than letting a bad rate become a graph that hangs
    while building or, worse, runs at the wrong pitch.
    """
    hint = f"usable nearby rates: {_suggest(rf_rate, af_rate, master_clock)}"

    if abs(rf_rate - round(rf_rate)) > 1e-3:
        raise ValueError(f"samp_rate {rf_rate!r} must be a whole number of Hz; {hint}")

    n = master_clock / rf_rate
    if abs(n - round(n)) > 1e-9 or not 1 <= round(n) <= MAX_USRP_HALFBAND:
        raise ValueError(
            f"samp_rate {rf_rate / 1e6:g} Msps is not the {master_clock / 1e6:g} MHz "
            f"master clock over an integer 1..{MAX_USRP_HALFBAND}, so the radio "
            f"cannot produce it; {hint}")

    ratio = _ratio_or_none(rf_rate, af_rate)
    if ratio is None:
        needed = Fraction(int(round(rf_rate)), int(af_rate)).numerator
        raise ValueError(
            f"samp_rate {rf_rate / 1e6:g} Msps against {af_rate} Hz audio needs a "
            f"{needed}-branch polyphase resampler (limit {MAX_RESAMP_INTERP}); {hint}")
    return ratio

# While keyed the speaker carries our own signal looped back through the
# radio, which is far stronger than anything on the band. Cap AF gain at
# unity for the duration so a high RX listening level doesn't blast the
# operator (or feed the mic) on every transmission.
TX_AF_GAIN_CEILING = 1.0
# Narrowest SSB passband the filter design stays sane at. The modulator
# clamps its transition width to 100 Hz (see Weaver_SSB_mod.grc), so a
# passband near that width would be all skirt and no flat top.
MIN_SSB_BANDWIDTH = 300.0
TX_PROCESSING = ("speech", "linear")


def _valid_tx_processing(mode: str) -> str:
    mode = str(mode)
    if mode not in TX_PROCESSING:
        raise ValueError(f"tx_processing must be one of {TX_PROCESSING}, got {mode!r}")
    return mode


class SSBTransceiver(gr.top_block):
    def __init__(self, cfg: Config, sim: bool = False, burst_callback=None):
        gr.top_block.__init__(self, "BigDish SSB transceiver", catch_exceptions=True)

        self.cfg = cfg
        self.sim = sim
        self._lock = threading.Lock()
        self._ptt = False
        self._start_time = time.time()
        # config tx_gain may itself exceed the ceiling; clamp before it reaches
        # the sink so the limit holds no matter how the app was started
        cfg.usrp.tx_gain = min(float(cfg.usrp.tx_gain), float(cfg.usrp.max_tx_gain))

        # Resolve the RF rate before anything downstream is sized by it: with
        # hardware present the radio gets the final word, and the resampler
        # ratio follows from whatever rate it actually agreed to.
        af_rate = int(cfg.audio.samp_rate)
        rf_rate = self._resolve_samp_rate(float(cfg.usrp.samp_rate), af_rate)
        cfg.usrp.samp_rate = rf_rate
        interp, decim = resampler_ratio(rf_rate, af_rate, self._master_clock)
        log.info("%.6f Msps RF <-> %d Hz audio: resampler %d/%d",
                 rf_rate / 1e6, af_rate, interp, decim)

        self._center_freq = cfg.usrp.center_freq
        self._offset = 0.0
        self._sideband = cfg.radio.sideband

        # Endpoints for digital-mode software, up before any audio block is
        # opened so the RX chain can be pointed straight at them.
        self.virtual_audio = VirtualAudio()
        if cfg.audio.virtual_devices:
            self.virtual_audio.start(monitor_device=cfg.audio.speaker_device)

        # ---------------- TX chain ----------------
        self.mic_src, self._mic_device = audio_devices.open_with_fallback(
            lambda dev: audio.source(af_rate, dev, True),
            cfg.audio.mic_device, "capture", log)
        self.mic_gain = blocks.multiply_const_ff(cfg.radio.mic_gain)
        # Fast-attack / slow-decay speech leveller, then a hard clip guard.
        self.agc = analog.agc2_ff(1e-1, 1e-4, 0.5, 1.0)
        self.limiter = analog.rail_ff(-0.95, 0.95)
        self.ssb_mod = Weaver_SSB_mod(
            samp_rate=af_rate,
            sideband=cfg.radio.sideband,
            ssb_high_cutoff=cfg.radio.ssb_high_cutoff,
            ssb_low_cutoff=cfg.radio.ssb_low_cutoff,
        )
        self.tx_resamp = grfilter.rational_resampler_ccc(
            interpolation=interp, decimation=decim)
        self.tx_lo = analog.sig_source_c(rf_rate, analog.GR_COS_WAVE, self._offset, 1, 0)
        self.tx_mixer = blocks.multiply_vcc(1)
        self.tx_drive = blocks.multiply_const_cc(cfg.radio.tx_drive)
        self.gate = ptt_burst_gate(
            usrp_sink=None,
            samp_rate=rf_rate,
            time_margin=cfg.radio.time_margin,
            ramp_len=int(rf_rate * cfg.radio.ramp_ms * 1e-3),
            idle_mode="drop",
            max_burst_secs=cfg.radio.max_burst_secs,
        )

        # The limiter stays in both paths — it is a splatter guard, not part
        # of the speech processing — so only the AGC is spliced in or out.
        self._tx_processing = _valid_tx_processing(cfg.radio.tx_processing)
        self.connect(self.mic_src, self.mic_gain)
        self._connect_tx_processing()
        self.connect(self.limiter, self.ssb_mod)
        self.connect(self.ssb_mod, self.tx_resamp, (self.tx_mixer, 0))
        self.connect(self.tx_lo, (self.tx_mixer, 1))
        self.connect(self.tx_mixer, self.tx_drive, self.gate)

        # ---------------- RX chain ----------------
        self.rx_lo = analog.sig_source_c(rf_rate, analog.GR_COS_WAVE, -self._offset, 1, 0)
        self.rx_mixer = blocks.multiply_vcc(1)
        self.rx_resamp = grfilter.rational_resampler_ccc(
            interpolation=decim, decimation=interp)
        self.ssb_demod = Weaver_SSB_demod(
            samp_rate=af_rate,
            sideband=cfg.radio.sideband,
            ssb_high_cutoff=cfg.radio.ssb_high_cutoff,
            ssb_low_cutoff=cfg.radio.ssb_low_cutoff,
        )
        self.af_gain = blocks.multiply_const_ff(cfg.radio.af_gain)
        # With virtual devices up, RX audio goes into the bigdish_rx sink and
        # a loopback carries it on to the operator's speakers, so WSJT-X and
        # the operator hear the same audio and the volume control moves only
        # what the operator hears.
        speaker = cfg.audio.speaker_device
        if self.virtual_audio.enabled:
            speaker = f"pulse:{self.virtual_audio.rx_sink}"
        self.spk_sink, self._spk_device = audio_devices.open_with_fallback(
            lambda dev: _make_nonblocking_sink(af_rate, dev),
            speaker, "playback", log)

        self.connect(self.rx_lo, (self.rx_mixer, 1))
        self.connect(self.rx_mixer, self.rx_resamp, self.ssb_demod,
                     self.af_gain, self.spk_sink)

        # ---------------- RF endpoints: USRP or sim loopback ----------------
        if sim:
            self._build_sim_rf(rf_rate)
        else:
            self._build_usrp_rf(rf_rate)

        # ---------------- FFT telemetry ----------------
        fft_size = cfg.fft.size
        keep_n = max(1, int(rf_rate / fft_size / cfg.fft.rate_fps))
        self.fft_v = blocks.stream_to_vector(gr.sizeof_gr_complex, fft_size)
        self.fft_keep = blocks.keep_one_in_n(gr.sizeof_gr_complex * fft_size, keep_n)
        self.fft_fft = fft.fft_vcc(fft_size, True, window.blackmanharris(fft_size), True, 1)
        self.fft_mag = blocks.complex_to_mag_squared(fft_size)
        # normalise so a full-scale tone sits near 0 dB
        self.fft_log = blocks.nlog10_ff(10, fft_size, -20 * math.log10(fft_size))
        self.fft_pub = zeromq.pub_sink(
            gr.sizeof_float, fft_size, cfg.zmq.fft, 100, False, -1, "", True, True)
        self.connect(self._rf_in, self.fft_v, self.fft_keep, self.fft_fft,
                     self.fft_mag, self.fft_log, self.fft_pub)

        # ---------------- audio monitor FFTs ----------------
        # Mic tap (post mic-gain, pre AGC: shows the true input level) and
        # RX-audio tap (demod output, pre AF gain so the volume slider does
        # not move the display). Two independent chains on two sockets: the
        # taps are paced by different clocks (sound card vs USRP/throttle),
        # so joining them through one selector/adder would let buffer drift
        # back-pressure the TX chain. The UI picks which one to draw.
        self._mic_fft = self._build_audio_fft(
            self.mic_gain, cfg.zmq.mic_fft, af_rate)
        self._spk_fft = self._build_audio_fft(
            self.ssb_demod, cfg.zmq.spk_fft, af_rate)

        # ---------------- burst-gate state tap ----------------
        self._burst_callback = burst_callback
        self.burst_tap = msg_tap(self._on_burst_msg)
        self.msg_connect((self.gate, "state"), (self.burst_tap, "in"))

    def _build_audio_fft(self, tap, addr, af_rate):
        """Float audio tap -> log-magnitude FFT frames -> zmq pub."""
        size = self.cfg.fft.audio_size
        keep = max(1, int(af_rate / size / self.cfg.fft.rate_fps))
        v = blocks.stream_to_vector(gr.sizeof_float, size)
        k = blocks.keep_one_in_n(gr.sizeof_float * size, keep)
        f = fft.fft_vfc(size, True, window.blackmanharris(size))
        m = blocks.complex_to_mag_squared(size)
        # normalise so a full-scale tone sits near 0 dB
        l = blocks.nlog10_ff(10, size, -20 * math.log10(size))
        p = zeromq.pub_sink(gr.sizeof_float, size, addr, 100, False, -1, "",
                            True, True)
        self.connect(tap, v, k, f, m, l, p)
        return (v, k, f, m, l, p)

    # ------------------------------------------------------------------
    # RF endpoint construction
    # ------------------------------------------------------------------

    def _resolve_samp_rate(self, requested: float, af_rate: int) -> float:
        """Settle the RF rate before anything is sized by it.

        Sets self._master_clock on the way (the radio's own clock when there
        is one, the X300 default in sim) so the validation and its suggested
        alternatives describe the hardware actually in use. With hardware
        present the rate is applied and read back: a rate UHD would coerce is
        an error, not something to run at silently — the resamplers built
        from it would put the audio off-pitch by the coercion ratio.
        """
        self._master_clock = X300_MASTER_CLOCK
        if self.sim:
            resampler_ratio(requested, af_rate, self._master_clock)
            return requested

        self._open_usrp()
        try:
            self._master_clock = float(self.usrp_source.get_clock_rate(0))
        except Exception as exc:  # older gr-uhd, or a device that won't say
            log.warning("master clock readback failed (%s); assuming %g MHz",
                        exc, self._master_clock / 1e6)
        resampler_ratio(requested, af_rate, self._master_clock)

        for dev in (self.usrp_sink, self.usrp_source):
            dev.set_samp_rate(requested)
        actual_tx = float(self.usrp_sink.get_samp_rate())
        actual_rx = float(self.usrp_source.get_samp_rate())
        if abs(actual_tx - actual_rx) > 1.0:
            raise ValueError(
                f"radio settled on different TX/RX rates ({actual_tx / 1e6:g} / "
                f"{actual_rx / 1e6:g} Msps); the graph needs one rate for both")
        if abs(actual_rx - requested) > 1.0:
            raise ValueError(
                f"radio coerced samp_rate {requested / 1e6:g} Msps to "
                f"{actual_rx / 1e6:g} Msps; usable nearby rates: "
                f"{_suggest(requested, af_rate, self._master_clock)}")
        return actual_rx

    def _open_usrp(self):
        """Create the USRP endpoints only — wiring happens in _build_usrp_rf.

        Split out so the rate can be negotiated with the radio before the
        resamplers (and everything else sized by rf_rate) are built.
        """
        from gnuradio import uhd

        dev_args = f"addr={self.cfg.usrp.addr}"
        stream_args = uhd.stream_args(cpu_format="fc32", args="", channels=[0])
        self.usrp_sink = uhd.usrp_sink(dev_args, stream_args, "")
        self.usrp_source = uhd.usrp_source(dev_args, stream_args)

    def _tune_request(self, hz: float):
        """Offset-tuned request: LO pushed clear of the passband.

        Keeps the DC spike (and TX LO leakage) out of the band we listen to.
        UHD compensates in the DDC/DUC, so the reported centre frequency —
        and every offset computed against self._center_freq — is unchanged.
        """
        from gnuradio import uhd

        return uhd.tune_request(hz, self.cfg.usrp.samp_rate * LO_OFFSET_FRACTION)

    def _build_usrp_rf(self, rf_rate):
        self.usrp_sink.set_center_freq(self._tune_request(self._center_freq), 0)
        self.usrp_sink.set_antenna("TX/RX", 0)
        self.usrp_sink.set_bandwidth(rf_rate, 0)
        self.usrp_sink.set_gain(self.cfg.usrp.tx_gain, 0)

        self.usrp_source.set_center_freq(self._tune_request(self._center_freq), 0)
        self.usrp_source.set_antenna("TX/RX", 0)
        self.usrp_source.set_gain(self.cfg.usrp.rx_gain, 0)

        # Clock/PPS sync, same sequence as the proven USRP_half_duplex_test.py
        for dev in (self.usrp_sink, self.usrp_source):
            dev.set_clock_source(self.cfg.usrp.clock_source, 0)
            self._sync_pc_clock_next_pps(dev)

        # Optional front-panel GPIO, bank FP0A: pin0 = forced-RX output,
        # pin1 = confirm input (the wiring the 1296_forced_rx graphs used).
        # The current TX-capable feeds don't use these pins, so this is off
        # by default ([usrp] gpio_control). When enabled, pin0 sits under
        # ATR control (asserted in RX/idle, released during TX) — verify
        # polarity on the bench before relying on it for a future feed.
        if self.cfg.usrp.gpio_control:
            control_mask = 0b000000000001
            confirm_mask = 0b000000000010
            try:
                g = self.usrp_source
                g.set_gpio_attr("FP0A", "CTRL", 0xFFF, control_mask)  # pin0: ATR
                g.set_gpio_attr("FP0A", "DDR", 0xFFF, control_mask)   # pin0: output
                g.set_gpio_attr("FP0A", "DDR", 0x000, confirm_mask)   # pin1: input
                g.set_gpio_attr("FP0A", "ATR_0X", 0xFFF, control_mask)  # idle: forced RX
                g.set_gpio_attr("FP0A", "ATR_RX", 0xFFF, control_mask)  # rx:   forced RX
                g.set_gpio_attr("FP0A", "ATR_TX", 0x000, control_mask)  # tx:   released
                g.set_gpio_attr("FP0A", "ATR_XX", 0x000, control_mask)  # fdx:  released
            except Exception as exc:
                log.warning("FP0A GPIO setup failed (continuing): %s", exc)

        self.gate.set_usrp(self.usrp_sink)
        self.connect(self.gate, self.usrp_sink)
        self.connect(self.usrp_source, (self.rx_mixer, 0))
        self._rf_in = self.usrp_source

    @staticmethod
    def _sync_pc_clock_next_pps(dev):
        _last_pps_time = dev.get_time_last_pps().get_real_secs()
        while _last_pps_time == dev.get_time_last_pps().get_real_secs():
            time.sleep(0.1)
        dev.set_time_next_pps(uhd_time_spec(int(time.time()) + 1))
        time.sleep(1)

    def _build_sim_rf(self, rf_rate):
        from gnuradio import channels

        # Real gate output goes to a null sink so burst tagging/dead-man
        # behaviour still runs; the audible/visible loopback is the TX
        # baseband through a simple 0/1 gate, summed with noise, so the RX
        # chain and FFT always have samples even while unkeyed.
        self.sim_null = blocks.null_sink(gr.sizeof_gr_complex)
        self.connect(self.gate, self.sim_null)

        self.sim_tx_gate = blocks.multiply_const_cc(0.0)
        self.sim_noise = analog.noise_source_c(analog.GR_GAUSSIAN, 1e-3, 0)
        self.sim_throttle = blocks.throttle(gr.sizeof_gr_complex, rf_rate, True)
        self.sim_channel = channels.channel_model(
            noise_voltage=0.0, frequency_offset=0.0, epsilon=1.0,
            taps=[1.0], noise_seed=0, block_tags=False)
        self.sim_add = blocks.add_vcc(1)

        self.connect(self.tx_drive, self.sim_tx_gate, (self.sim_add, 0))
        self.connect(self.sim_noise, self.sim_throttle, (self.sim_add, 1))
        self.connect(self.sim_add, self.sim_channel)
        self.connect(self.sim_channel, (self.rx_mixer, 0))
        self._rf_in = self.sim_channel

    # ------------------------------------------------------------------
    # burst tap
    # ------------------------------------------------------------------

    def _on_burst_msg(self, key, value):
        if self._burst_callback is None:
            return
        if key == "tx_start":
            self._burst_callback({"event": "tx_start", "t": float(value)})
        elif key == "tx_end":
            self._burst_callback({"event": "tx_end", "nsamples": int(value)})

    def set_burst_callback(self, cb):
        self._burst_callback = cb

    # ------------------------------------------------------------------
    # control API (called from the ZMQ control thread)
    # ------------------------------------------------------------------

    @property
    def ptt(self) -> bool:
        return self._ptt

    def set_ptt(self, key: bool):
        with self._lock:
            self._ptt = bool(key)
            self.gate.set_ptt(self._ptt)
            if self.sim:
                self.sim_tx_gate.set_k(1.0 if self._ptt else 0.0)
            self._apply_af_gain()

    @property
    def dial_freq(self) -> float:
        return self._center_freq + self._offset

    def set_dial_freq(self, hz: float):
        """Move the digital offset when possible; retune the LO for big jumps.

        The control server must reject this while keyed (LO retunes mid-burst
        are not allowed); offset moves are glitch-free either way.
        """
        rf_rate = self.cfg.usrp.samp_rate
        offset = hz - self._center_freq
        if abs(offset) >= 0.4 * rf_rate / 2:
            if self.sim:
                raise ValueError(
                    f"dial {hz/1e6:.4f} MHz outside sim passband "
                    f"(center fixed at {self._center_freq/1e6:.4f} MHz)")
            self._center_freq = round(hz / 100e3) * 100e3
            offset = hz - self._center_freq
            # offset tune the USRP to remove DC spike from the passband
            self.usrp_sink.set_center_freq(self._tune_request(self._center_freq), 0)
            self.usrp_source.set_center_freq(self._tune_request(self._center_freq), 0)
        self._offset = offset
        self.rx_lo.set_frequency(-offset)
        self.tx_lo.set_frequency(offset)

    def set_sideband(self, sideband: str):
        if sideband not in ("upper", "lower"):
            raise ValueError("sideband must be 'upper' or 'lower'")
        self._sideband = sideband
        self.ssb_mod.set_sideband(sideband)
        self.ssb_demod.set_sideband(sideband)

    def verify_audio_routing(self):
        """Confirm the audio blocks landed on the nodes they were told to.

        Called once the graph is running: the ALSA plugins report success
        even when they silently fall back to the default device, so the only
        way to know a "pulse:<node>" device took effect is to look.
        """
        for device, kind in ((self._mic_device, "capture"),
                             (self._spk_device, "playback")):
            if str(device).startswith("pulse:"):
                ensure_routed(device.split(":", 1)[1], kind)

    def _connect_tx_processing(self):
        if self._tx_processing == "speech":
            self.connect(self.mic_gain, self.agc, self.limiter)
        else:
            self.connect(self.mic_gain, self.limiter)

    def _disconnect_tx_processing(self):
        if self._tx_processing == "speech":
            self.disconnect(self.mic_gain, self.agc, self.limiter)
        else:
            self.disconnect(self.mic_gain, self.limiter)

    def set_tx_processing(self, mode: str):
        """Switch the mic path between voice ("speech") and digital ("linear").

        Restructures the graph, so it takes the top block's lock and is
        refused while keyed — same rule as an audio device swap.
        """
        mode = _valid_tx_processing(mode)
        if mode == self._tx_processing:
            return
        if self._ptt:
            raise RuntimeError("refusing to change TX processing while keyed")
        self.lock()
        try:
            self._disconnect_tx_processing()
            self._tx_processing = mode
            self.cfg.radio.tx_processing = mode
            self._connect_tx_processing()
        finally:
            self.unlock()
        log.info("TX processing now %s (AGC %s)", mode,
                 "in path" if mode == "speech" else "bypassed")

    def set_ssb_cutoffs(self, low: float, high: float):
        """Retune the SSB passband on both mod and demod, live.

        The Weaver blocks recompute their FIR taps and move the Weaver LO to
        the new passband centre, so audio pitch is unchanged — only the
        filter skirts move. Refused while keyed: swapping taps mid-burst
        changes the block's history (and so the TX latency) underneath a
        burst whose start time is already stamped.
        """
        low, high = float(low), float(high)
        nyquist = self.cfg.audio.samp_rate / 2
        if not 0 <= low < high <= nyquist:
            raise ValueError(
                f"SSB cutoffs must satisfy 0 <= low < high <= {nyquist:g} Hz "
                f"(got {low:g}, {high:g})")
        if high - low < MIN_SSB_BANDWIDTH:
            raise ValueError(
                f"SSB passband {high - low:g} Hz narrower than the "
                f"{MIN_SSB_BANDWIDTH:g} Hz minimum")
        if self._ptt:
            raise RuntimeError("refusing to change the SSB filter while keyed")

        self.cfg.radio.ssb_low_cutoff = low
        self.cfg.radio.ssb_high_cutoff = high
        for block in (self.ssb_mod, self.ssb_demod):
            block.set_ssb_high_cutoff(high)
            block.set_ssb_low_cutoff(low)
        log.info("SSB passband now %g-%g Hz", low, high)

    def set_rx_gain(self, gain: float):
        self.cfg.usrp.rx_gain = float(gain)
        if not self.sim:
            self.usrp_source.set_gain(gain, 0)

    def set_tx_gain(self, gain: float):
        gain = float(gain)
        limit = float(self.cfg.usrp.max_tx_gain)
        if gain > limit:
            log.warning("tx_gain %.1f dB above max_tx_gain %.1f dB; clamping",
                        gain, limit)
            gain = limit
        self.cfg.usrp.tx_gain = gain
        if not self.sim:
            self.usrp_sink.set_gain(gain, 0)

    def set_af_gain(self, gain: float):
        self.cfg.radio.af_gain = float(gain)
        self._apply_af_gain()

    def _apply_af_gain(self):
        """Push the AF gain the operator asked for, capped while keyed.

        cfg.radio.af_gain always holds the requested value, so unkeying
        restores it and the status heartbeat keeps reporting the setting
        rather than the transient TX cap.
        """
        gain = float(self.cfg.radio.af_gain)
        if self._ptt:
            gain = min(gain, TX_AF_GAIN_CEILING)
        self.af_gain.set_k(gain)

    def set_mic_gain(self, gain: float):
        self.cfg.radio.mic_gain = float(gain)
        self.mic_gain.set_k(gain)

    def set_tx_drive(self, drive: float):
        self.cfg.radio.tx_drive = float(drive)
        self.tx_drive.set_k(drive)

    def set_audio_devices(self, mic_device: str | None, speaker_device: str | None):
        """Hot-swap audio blocks. Refused while keyed (caller enforces too)."""
        if self._ptt:
            raise RuntimeError("refusing to change audio devices while keyed")
        af_rate = self.cfg.audio.samp_rate
        # what to put back if the new devices only fail once the graph runs
        previous = (self.mic_src, self._mic_device, self.spk_sink, self._spk_device)
        self.lock()
        try:
            if mic_device and mic_device != self._mic_device:
                # through audio_devices, so "pulse:<node>" names from the UI
                # dropdown work here exactly as they do at startup
                new_src = audio_devices.open_device(
                    lambda dev: audio.source(af_rate, dev, True),
                    mic_device, "capture", log)
                self.disconnect(self.mic_src, self.mic_gain)
                self.mic_src = new_src
                self._mic_device = mic_device
                self.cfg.audio.mic_device = mic_device
                self.connect(self.mic_src, self.mic_gain)
            if speaker_device and speaker_device != self._spk_device:
                new_sink = audio_devices.open_device(
                    lambda dev: _make_nonblocking_sink(af_rate, dev),
                    speaker_device, "playback", log)
                self.disconnect(self.af_gain, self.spk_sink)
                self.spk_sink = new_sink
                self._spk_device = speaker_device
                self.cfg.audio.speaker_device = speaker_device
                self.connect(self.af_gain, self.spk_sink)
        except Exception:
            self.unlock()
            raise
        try:
            self.unlock()
        except Exception as exc:
            # An ALSA device can construct happily and only fail when the
            # graph restarts ("check topology failed"). Put the working
            # devices back rather than leaving the radio deaf and mute.
            log.error("audio device change failed on restart (%s); reverting "
                      "to mic '%s', speaker '%s'", exc, previous[1], previous[3])
            self._revert_audio_devices(previous)
            raise RuntimeError(
                f"could not switch audio devices ({exc}); kept "
                f"mic '{previous[1]}', speaker '{previous[3]}'") from exc

    def _revert_audio_devices(self, previous):
        mic_src, mic_device, spk_sink, spk_device = previous
        self.lock()
        try:
            if self.mic_src is not mic_src:
                self.disconnect(self.mic_src, self.mic_gain)
                self.mic_src = mic_src
                self._mic_device = mic_device
                self.cfg.audio.mic_device = mic_device
                self.connect(self.mic_src, self.mic_gain)
            if self.spk_sink is not spk_sink:
                self.disconnect(self.af_gain, self.spk_sink)
                self.spk_sink = spk_sink
                self._spk_device = spk_device
                self.cfg.audio.speaker_device = spk_device
                self.connect(self.af_gain, self.spk_sink)
        finally:
            self.unlock()

    def get_state(self) -> dict:
        state = {
            "ptt": self._ptt,
            "dial_freq": self.dial_freq,
            "center_freq": self._center_freq,
            "offset": self._offset,
            "rx_gain": self.cfg.usrp.rx_gain,
            "tx_gain": self.cfg.usrp.tx_gain,
            "sideband": self._sideband,
            "tx_processing": self._tx_processing,
            "ssb_low_cutoff": self.cfg.radio.ssb_low_cutoff,
            "ssb_high_cutoff": self.cfg.radio.ssb_high_cutoff,
            "af_gain": self.cfg.radio.af_gain,
            "mic_gain": self.cfg.radio.mic_gain,
            "tx_drive": self.cfg.radio.tx_drive,
            "samp_rate": self.cfg.usrp.samp_rate,
            "fft_size": self.cfg.fft.size,
            "wsjtx_tx_sink": (self.virtual_audio.tx_sink
                              if self.virtual_audio.enabled else ""),
            "mic_device": self._mic_device,
            "speaker_device": self._spk_device,
            "sim": self.sim,
            "uptime": time.time() - self._start_time,
        }
        if not self.sim:
            try:
                state["device_time"] = self.usrp_source.get_time_now().get_real_secs()
                if self.cfg.usrp.gpio_control:
                    state["gpio_confirm"] = bool(
                        self.usrp_source.get_gpio_attr("FP0A", "READBACK") & 0b10)
            except Exception:
                pass
        return state


def uhd_time_spec(secs):
    from gnuradio import uhd
    return uhd.time_spec(secs)


def _make_nonblocking_sink(samp_rate, device):
    """Audio sink with ok_to_block=False, so a stalled/vanished output
    device (headphones unplugged) drops audio instead of back-pressuring
    and freezing the whole RX chain.

    GR's ALSA sink does not raise cleanly on a bad device in non-blocking
    mode (it retries the open forever and can segfault), so validate the
    device with a briefly-constructed blocking sink first — that one does
    raise RuntimeError, which lets the fallback chain work.
    """
    probe = audio.sink(int(samp_rate), device, True)
    del probe
    return audio.sink(int(samp_rate), device, False)
