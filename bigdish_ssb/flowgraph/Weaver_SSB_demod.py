# -*- coding: utf-8 -*-
# GENERATED FILE - do not edit by hand.
# Source: gnu_radio_components/mod_and_demod/Weaver_SSB_demod.grc
# Regenerate with:
#   grcc -o bigdish_ssb/flowgraph gnu_radio_components/mod_and_demod/Weaver_SSB_demod.grc

#
# SPDX-License-Identifier: GPL-3.0
#
# GNU Radio Python Flow Graph
# Title: Weaver SSB demodulator
# Author: dsheen
# GNU Radio version: 3.10.12.0

from gnuradio import analog
from gnuradio import blocks
from gnuradio import filter
from gnuradio.filter import firdes
from gnuradio import gr
from gnuradio.fft import window
import sys
import signal
import threading







class Weaver_SSB_demod(gr.hier_block2):
    def __init__(self, samp_rate=48e3, sideband='upper', ssb_high_cutoff=3.0e3, ssb_low_cutoff=20.0):
        gr.hier_block2.__init__(
            self, "Weaver SSB demodulator",
                gr.io_signature(1, 1, gr.sizeof_gr_complex*1),
                gr.io_signature(1, 1, gr.sizeof_float*1),
        )

        ##################################################
        # Parameters
        ##################################################
        self.samp_rate = samp_rate
        self.sideband = sideband
        self.ssb_high_cutoff = ssb_high_cutoff
        self.ssb_low_cutoff = ssb_low_cutoff

        ##################################################
        # Variables
        ##################################################
        self.ssb_filter_cf = ssb_filter_cf = (ssb_low_cutoff + ssb_high_cutoff)/2.0
        self.ssb_filter_bw = ssb_filter_bw = ssb_high_cutoff - ssb_low_cutoff
        self.offset_sign = offset_sign = 1 if sideband=='upper' else -1

        ##################################################
        # Blocks
        ##################################################

        self.weaver_LO_2 = analog.sig_source_c(samp_rate, analog.GR_COS_WAVE, (offset_sign*ssb_filter_cf), 1, 0, 0)
        self.weaver_LO_1 = analog.sig_source_c(samp_rate, analog.GR_COS_WAVE, (offset_sign*ssb_filter_cf), 1, 0, 0)
        self.low_pass_filter_0 = filter.fir_filter_ccf(
            1,
            firdes.low_pass(
                1,
                samp_rate,
                (ssb_filter_bw/2),
                (min(ssb_low_cutoff, ssb_filter_bw/20)),
                window.WIN_BLACKMAN,
                6.76))
        self.blocks_multiply_xx_0 = blocks.multiply_vcc(1)
        self.blocks_multiply_const_vxx_0 = blocks.multiply_const_ff(offset_sign)
        self.blocks_multiply_conjugate_cc_0 = blocks.multiply_conjugate_cc(1)
        self.blocks_complex_to_float_0 = blocks.complex_to_float(1)
        self.blocks_add_xx_0 = blocks.add_vff(1)


        ##################################################
        # Connections
        ##################################################
        self.connect((self.blocks_add_xx_0, 0), (self, 0))
        self.connect((self.blocks_complex_to_float_0, 0), (self.blocks_add_xx_0, 0))
        self.connect((self.blocks_complex_to_float_0, 1), (self.blocks_multiply_const_vxx_0, 0))
        self.connect((self.blocks_multiply_conjugate_cc_0, 0), (self.low_pass_filter_0, 0))
        self.connect((self.blocks_multiply_const_vxx_0, 0), (self.blocks_add_xx_0, 1))
        self.connect((self.blocks_multiply_xx_0, 0), (self.blocks_complex_to_float_0, 0))
        self.connect((self.low_pass_filter_0, 0), (self.blocks_multiply_xx_0, 0))
        self.connect((self, 0), (self.blocks_multiply_conjugate_cc_0, 0))
        self.connect((self.weaver_LO_1, 0), (self.blocks_multiply_conjugate_cc_0, 1))
        self.connect((self.weaver_LO_2, 0), (self.blocks_multiply_xx_0, 1))


    def get_samp_rate(self):
        return self.samp_rate

    def set_samp_rate(self, samp_rate):
        self.samp_rate = samp_rate
        self.low_pass_filter_0.set_taps(firdes.low_pass(1, self.samp_rate, (self.ssb_filter_bw/2), (min(self.ssb_low_cutoff, self.ssb_filter_bw/20)), window.WIN_BLACKMAN, 6.76))
        self.weaver_LO_1.set_sampling_freq(self.samp_rate)
        self.weaver_LO_2.set_sampling_freq(self.samp_rate)

    def get_sideband(self):
        return self.sideband

    def set_sideband(self, sideband):
        self.sideband = sideband
        self.set_offset_sign(1 if self.sideband=='upper' else -1)

    def get_ssb_high_cutoff(self):
        return self.ssb_high_cutoff

    def set_ssb_high_cutoff(self, ssb_high_cutoff):
        self.ssb_high_cutoff = ssb_high_cutoff
        self.set_ssb_filter_bw(self.ssb_high_cutoff - self.ssb_low_cutoff)
        self.set_ssb_filter_cf((self.ssb_low_cutoff + self.ssb_high_cutoff)/2.0)

    def get_ssb_low_cutoff(self):
        return self.ssb_low_cutoff

    def set_ssb_low_cutoff(self, ssb_low_cutoff):
        self.ssb_low_cutoff = ssb_low_cutoff
        self.set_ssb_filter_bw(self.ssb_high_cutoff - self.ssb_low_cutoff)
        self.set_ssb_filter_cf((self.ssb_low_cutoff + self.ssb_high_cutoff)/2.0)
        self.low_pass_filter_0.set_taps(firdes.low_pass(1, self.samp_rate, (self.ssb_filter_bw/2), (min(self.ssb_low_cutoff, self.ssb_filter_bw/20)), window.WIN_BLACKMAN, 6.76))

    def get_ssb_filter_cf(self):
        return self.ssb_filter_cf

    def set_ssb_filter_cf(self, ssb_filter_cf):
        self.ssb_filter_cf = ssb_filter_cf
        self.weaver_LO_1.set_frequency((self.offset_sign*self.ssb_filter_cf))
        self.weaver_LO_2.set_frequency((self.offset_sign*self.ssb_filter_cf))

    def get_ssb_filter_bw(self):
        return self.ssb_filter_bw

    def set_ssb_filter_bw(self, ssb_filter_bw):
        self.ssb_filter_bw = ssb_filter_bw
        self.low_pass_filter_0.set_taps(firdes.low_pass(1, self.samp_rate, (self.ssb_filter_bw/2), (min(self.ssb_low_cutoff, self.ssb_filter_bw/20)), window.WIN_BLACKMAN, 6.76))

    def get_offset_sign(self):
        return self.offset_sign

    def set_offset_sign(self, offset_sign):
        self.offset_sign = offset_sign
        self.blocks_multiply_const_vxx_0.set_k(self.offset_sign)
        self.weaver_LO_1.set_frequency((self.offset_sign*self.ssb_filter_cf))
        self.weaver_LO_2.set_frequency((self.offset_sign*self.ssb_filter_cf))

