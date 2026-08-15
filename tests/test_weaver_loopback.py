"""Offline DSP tests for the Weaver SSB modulator/demodulator pair.

Runs entirely in software (no USRP, no audio hardware):
  * mod output must put all energy in the selected sideband (opposite
    sideband suppressed by > 40 dB)
  * mod -> matched demod must recover the test tones at their original
    frequencies
  * mod -> opposite-sideband demod must recover almost nothing

Run with:  conda run -n radioconda python -m pytest tests/test_weaver_loopback.py
"""

import sys
import pathlib

import numpy as np
import pytest
from gnuradio import gr, blocks

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from bigdish_ssb.flowgraph.Weaver_SSB_mod import Weaver_SSB_mod
from bigdish_ssb.flowgraph.Weaver_SSB_demod import Weaver_SSB_demod

SAMP_RATE = 48e3
TONES_HZ = (700.0, 1900.0)
DURATION_S = 2.0
SETTLE_S = 0.5  # discard filter transients


def make_two_tone(duration_s=DURATION_S):
    t = np.arange(int(SAMP_RATE * duration_s)) / SAMP_RATE
    audio = sum(0.4 * np.sin(2 * np.pi * f * t) for f in TONES_HZ)
    return audio.astype(np.float32)


def run_graph(src_data, *chain_blocks, complex_out):
    tb = gr.top_block()
    src = blocks.vector_source_f(src_data.tolist(), repeat=False)
    sink = (blocks.vector_sink_c() if complex_out else blocks.vector_sink_f())
    prev = src
    for blk in chain_blocks:
        tb.connect(prev, blk)
        prev = blk
    tb.connect(prev, sink)
    tb.run()
    out = np.array(sink.data())
    return out[int(SAMP_RATE * SETTLE_S):]


def band_power_db(x, f_lo, f_hi):
    """Total power (dB) in [f_lo, f_hi) Hz. Negative frequencies allowed
    for complex input."""
    spec = np.fft.fftshift(np.fft.fft(x * np.hanning(len(x))))
    freqs = np.fft.fftshift(np.fft.fftfreq(len(x), 1 / SAMP_RATE))
    mask = (freqs >= f_lo) & (freqs < f_hi)
    return 10 * np.log10(np.sum(np.abs(spec[mask]) ** 2) + 1e-30)


@pytest.mark.parametrize("sideband", ["upper", "lower"])
def test_mod_sideband_suppression(sideband):
    mod = Weaver_SSB_mod(samp_rate=SAMP_RATE, sideband=sideband)
    iq = run_graph(make_two_tone(), mod, complex_out=True)

    wanted = band_power_db(iq, 20, 3000) if sideband == "upper" \
        else band_power_db(iq, -3000, -20)
    unwanted = band_power_db(iq, -3000, -20) if sideband == "upper" \
        else band_power_db(iq, 20, 3000)

    assert wanted - unwanted > 40, (
        f"{sideband}: opposite sideband only {wanted - unwanted:.1f} dB down")


@pytest.mark.parametrize("sideband", ["upper", "lower"])
def test_mod_demod_recovers_tones(sideband):
    mod = Weaver_SSB_mod(samp_rate=SAMP_RATE, sideband=sideband)
    demod = Weaver_SSB_demod(samp_rate=SAMP_RATE, sideband=sideband)
    audio_out = run_graph(make_two_tone(), mod, demod, complex_out=False)

    total = band_power_db(audio_out, 20, 3000)
    tone_power = sum(
        10 ** (band_power_db(audio_out, f - 50, f + 50) / 10) for f in TONES_HZ)
    tone_db = 10 * np.log10(tone_power)

    assert total > -40, "no meaningful audio recovered"
    # nearly all in-band energy should be at the two tone frequencies
    assert total - tone_db < 1.0, (
        f"{sideband}: {total - tone_db:.2f} dB of in-band energy is not at the tones")


def test_opposite_sideband_demod_rejects():
    mod = Weaver_SSB_mod(samp_rate=SAMP_RATE, sideband="upper")
    demod_matched = Weaver_SSB_demod(samp_rate=SAMP_RATE, sideband="upper")
    demod_wrong = Weaver_SSB_demod(samp_rate=SAMP_RATE, sideband="lower")

    matched = run_graph(make_two_tone(), mod, demod_matched, complex_out=False)
    mod2 = Weaver_SSB_mod(samp_rate=SAMP_RATE, sideband="upper")
    wrong = run_graph(make_two_tone(), mod2, demod_wrong, complex_out=False)

    matched_db = band_power_db(matched, 20, 3000)
    wrong_db = band_power_db(wrong, 20, 3000)
    assert matched_db - wrong_db > 30, (
        f"opposite-sideband demod only {matched_db - wrong_db:.1f} dB down")
