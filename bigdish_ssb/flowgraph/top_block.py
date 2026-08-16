"""Headless SSB transceiver top block.

TX:  mic (pipewire) -> mic gain -> AGC -> limiter -> Weaver SSB mod (48k)
     -> 625/24 resampler (1.25 Msps) -> +offset mixer -> tx drive
     -> ptt_burst_gate -> USRP sink (tagged bursts drive the X300 ATR)

RX:  USRP source -> -offset mixer -> 24/625 resampler -> Weaver SSB demod
     -> AF gain -> speaker (pipewire)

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

# 48 kHz <-> 1.25 Msps, the ratio proven in 1296_forced_rx_with_48KHz_audio.grc
RESAMP_INTERP = 625
RESAMP_DECIM = 24

# While keyed the speaker carries our own signal looped back through the
# radio, which is far stronger than anything on the band. Cap AF gain at
# unity for the duration so a high RX listening level doesn't blast the
# operator (or feed the mic) on every transmission.
TX_AF_GAIN_CEILING = 1.0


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

        rf_rate = cfg.usrp.samp_rate
        af_rate = cfg.audio.samp_rate
        assert af_rate * RESAMP_INTERP == rf_rate * RESAMP_DECIM, \
            "audio/RF rates no longer match the fixed 625/24 resampler ratio"

        self._center_freq = cfg.usrp.center_freq
        self._offset = 0.0
        self._sideband = cfg.radio.sideband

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
            interpolation=RESAMP_INTERP, decimation=RESAMP_DECIM)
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

        self.connect(self.mic_src, self.mic_gain, self.agc, self.limiter, self.ssb_mod)
        self.connect(self.ssb_mod, self.tx_resamp, (self.tx_mixer, 0))
        self.connect(self.tx_lo, (self.tx_mixer, 1))
        self.connect(self.tx_mixer, self.tx_drive, self.gate)

        # ---------------- RX chain ----------------
        self.rx_lo = analog.sig_source_c(rf_rate, analog.GR_COS_WAVE, -self._offset, 1, 0)
        self.rx_mixer = blocks.multiply_vcc(1)
        self.rx_resamp = grfilter.rational_resampler_ccc(
            interpolation=RESAMP_DECIM, decimation=RESAMP_INTERP)
        self.ssb_demod = Weaver_SSB_demod(
            samp_rate=af_rate,
            sideband=cfg.radio.sideband,
            ssb_high_cutoff=cfg.radio.ssb_high_cutoff,
            ssb_low_cutoff=cfg.radio.ssb_low_cutoff,
        )
        self.af_gain = blocks.multiply_const_ff(cfg.radio.af_gain)
        self.spk_sink, self._spk_device = audio_devices.open_with_fallback(
            lambda dev: _make_nonblocking_sink(af_rate, dev),
            cfg.audio.speaker_device, "playback", log)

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

    def _build_usrp_rf(self, rf_rate):
        from gnuradio import uhd

        dev_args = f"addr={self.cfg.usrp.addr}"
        stream_args = uhd.stream_args(cpu_format="fc32", args="", channels=[0])

        self.usrp_sink = uhd.usrp_sink(dev_args, stream_args, "")
        self.usrp_sink.set_samp_rate(rf_rate)
        self.usrp_sink.set_center_freq(uhd.tune_request(self._center_freq,rf_rate*0.6), 0)
        self.usrp_sink.set_antenna("TX/RX", 0)
        self.usrp_sink.set_bandwidth(rf_rate, 0)
        self.usrp_sink.set_gain(self.cfg.usrp.tx_gain, 0)

        self.usrp_source = uhd.usrp_source(dev_args, stream_args)
        self.usrp_source.set_samp_rate(rf_rate)
        self.usrp_source.set_center_freq(uhd.tune_request(self._center_freq,rf_rate*0.6), 0)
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
            #offset tune the USRP to remove DC spike from the passband
            self.usrp_sink.set_center_freq(uhd.tune_request(self._center_freq,rf_rate*0.6), 0)
            self.usrp_source.set_center_freq(uhd.tune_request(self._center_freq,rf_rate*0.6), 0)
        self._offset = offset
        self.rx_lo.set_frequency(-offset)
        self.tx_lo.set_frequency(offset)

    def set_sideband(self, sideband: str):
        if sideband not in ("upper", "lower"):
            raise ValueError("sideband must be 'upper' or 'lower'")
        self._sideband = sideband
        self.ssb_mod.set_sideband(sideband)
        self.ssb_demod.set_sideband(sideband)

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
        self.lock()
        try:
            if mic_device and mic_device != self._mic_device:
                new_src = audio.source(af_rate, mic_device, True)
                self.disconnect(self.mic_src, self.mic_gain)
                self.mic_src = new_src
                self._mic_device = mic_device
                self.cfg.audio.mic_device = mic_device
                self.connect(self.mic_src, self.mic_gain)
            if speaker_device and speaker_device != self._spk_device:
                new_sink = _make_nonblocking_sink(af_rate, speaker_device)
                self.disconnect(self.af_gain, self.spk_sink)
                self.spk_sink = new_sink
                self._spk_device = speaker_device
                self.cfg.audio.speaker_device = speaker_device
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
            "af_gain": self.cfg.radio.af_gain,
            "mic_gain": self.cfg.radio.mic_gain,
            "tx_drive": self.cfg.radio.tx_drive,
            "samp_rate": self.cfg.usrp.samp_rate,
            "fft_size": self.cfg.fft.size,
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
