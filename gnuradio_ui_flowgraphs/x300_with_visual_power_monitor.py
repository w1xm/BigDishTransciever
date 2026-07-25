#!/usr/bin/env python3
# -*- coding: utf-8 -*-

#
# SPDX-License-Identifier: GPL-3.0
#
# GNU Radio Python Flow Graph
# Title: x300 with visual power monitor and cal
# GNU Radio version: 3.10.12.0

from PyQt5 import Qt
from gnuradio import qtgui
import os
import sys
import logging as log

def get_state_directory() -> str:
    oldpath = os.path.expanduser("~/.grc_gnuradio")
    try:
        from gnuradio.gr import paths
        newpath = paths.persistent()
        if os.path.exists(newpath):
            return newpath
        if os.path.exists(oldpath):
            log.warning(f"Found persistent state path '{newpath}', but file does not exist. " +
                     f"Old default persistent state path '{oldpath}' exists; using that. " +
                     "Please consider moving state to new location.")
            return oldpath
        # Default to the correct path if both are configured.
        # neither old, nor new path exist: create new path, return that
        os.makedirs(newpath, exist_ok=True)
        return newpath
    except (ImportError, NameError):
        log.warning("Could not retrieve GNU Radio persistent state directory from GNU Radio. " +
                 "Trying defaults.")
        xdgstate = os.getenv("XDG_STATE_HOME", os.path.expanduser("~/.local/state"))
        xdgcand = os.path.join(xdgstate, "gnuradio")
        if os.path.exists(xdgcand):
            return xdgcand
        if os.path.exists(oldpath):
            log.warning(f"Using legacy state path '{oldpath}'. Please consider moving state " +
                     f"files to '{xdgcand}'.")
            return oldpath
        # neither old, nor new path exist: create new path, return that
        os.makedirs(xdgcand, exist_ok=True)
        return xdgcand

sys.path.append(os.environ.get('GRC_HIER_PATH', get_state_directory()))

from PyQt5 import Qt
import sip
from gnuradio import fosphor
from gnuradio.fft import window
from PyQt5 import QtCore
from Weaver_SSB_demod import Weaver_SSB_demod  # grc-generated hier_block
from gnuradio import analog
from gnuradio import audio
from gnuradio import blocks
from gnuradio import filter
from gnuradio.filter import firdes
from gnuradio import gr
import signal
from argparse import ArgumentParser
from gnuradio.eng_arg import eng_float, intx
from gnuradio import eng_notation
from gnuradio import uhd
import time
import threading


def snipfcn_snippet_0(self):
    # print the GPIO bank information
    temp_gpio_bank=self.usrp0.get_gpio_banks(0)
    print('GPIO Banks:')
    print(temp_gpio_bank)

    control_mask = self.output_mask
    confirm_mask=self.input_mask

    self.usrp0.set_gpio_attr('FP0A', 'CTRL', 0x000, 0xFFF ^ (control_mask | confirm_mask))  #set pins 2 and 3manual
    self.usrp0.set_gpio_attr('FP0A', 'DDR', 0xFFF, control_mask) #set pin 2 as output
    self.usrp0.set_gpio_attr('FP0A', 'DDR', 0x000, confirm_mask) #set pin 3 as input
    self.usrp0.set_gpio_attr('FP0A', 'OUT', 0x001 , control_mask)

    #temp_gpio_ctrl = self.uhd_usrp_source_0.get_gpio_attr("FP0A","CTRL")
    #print('Attribute: FP0A, CTRL')
    #print(temp_gpio_ctrl)

    #temp_gpio_ddr = self.uhd_usrp_source_0.get_gpio_attr("FP0A","DDR")
    #print('Attribute: FP0A, DDR')
    #print(temp_gpio_ddr)

    temp_gpio_out = self.usrp0.get_gpio_attr("FP0A","OUT")
    print('Attribute: FP0A, OUT')
    print(temp_gpio_out)


def snippets_main_after_init(tb):
    snipfcn_snippet_0(tb)

class x300_with_visual_power_monitor(gr.top_block, Qt.QWidget):

    def __init__(self):
        gr.top_block.__init__(self, "x300 with visual power monitor and cal", catch_exceptions=True)
        Qt.QWidget.__init__(self)
        self.setWindowTitle("x300 with visual power monitor and cal")
        qtgui.util.check_set_qss()
        try:
            self.setWindowIcon(Qt.QIcon.fromTheme('gnuradio-grc'))
        except BaseException as exc:
            print(f"Qt GUI: Could not set Icon: {str(exc)}", file=sys.stderr)
        self.top_scroll_layout = Qt.QVBoxLayout()
        self.setLayout(self.top_scroll_layout)
        self.top_scroll = Qt.QScrollArea()
        self.top_scroll.setFrameStyle(Qt.QFrame.NoFrame)
        self.top_scroll_layout.addWidget(self.top_scroll)
        self.top_scroll.setWidgetResizable(True)
        self.top_widget = Qt.QWidget()
        self.top_scroll.setWidget(self.top_widget)
        self.top_layout = Qt.QVBoxLayout(self.top_widget)
        self.top_grid_layout = Qt.QGridLayout()
        self.top_layout.addLayout(self.top_grid_layout)

        self.settings = Qt.QSettings("gnuradio/flowgraphs", "x300_with_visual_power_monitor")

        try:
            geometry = self.settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
        except BaseException as exc:
            print(f"Qt GUI: Could not restore geometry: {str(exc)}", file=sys.stderr)
        self.flowgraph_started = threading.Event()

        ##################################################
        # Variables
        ##################################################
        self.samp_rate = samp_rate = 1.25e6
        self.rf_gain = rf_gain = 20
        self.lna_gain = lna_gain = 38
        self.k = k = 1.3806e-23
        self.fudge_gain = fudge_gain = 4
        self.temperature_correction = temperature_correction = 1/(k*samp_rate)*10**(-(rf_gain+lna_gain+fudge_gain)/10)
        self.rf_freq = rf_freq = 1296.0e6
        self.oversample = oversample = 4
        self.output_mask = output_mask = 0b000000000001
        self.int_rate = int_rate = 24
        self.input_mask = input_mask = 0b000000000010
        self.demod_center = demod_center = 0
        self.dec_rate = dec_rate = 625
        self.calibrator_cycle_time = calibrator_cycle_time = 2
        self.R = R = 50

        ##################################################
        # Blocks
        ##################################################

        self._demod_center_range = qtgui.Range(-5e5, 5e5, 10, 0, 200)
        self._demod_center_win = qtgui.RangeWidget(self._demod_center_range, self.set_demod_center, "Demod Center Offset", "counter_slider", float, QtCore.Qt.Horizontal)
        self.top_grid_layout.addWidget(self._demod_center_win, 4, 0, 1, 1)
        for r in range(4, 5):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 1):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.usrp0 = uhd.usrp_source(
            ",".join(("addr=172.25.14.11", '')),
            uhd.stream_args(
                cpu_format="fc32",
                args='',
                channels=list(range(0,1)),
            ),
        )
        self.usrp0.set_samp_rate(samp_rate)
        _last_pps_time = self.usrp0.get_time_last_pps().get_real_secs()
        # Poll get_time_last_pps() every 50 ms until a change is seen
        while(self.usrp0.get_time_last_pps().get_real_secs() == _last_pps_time):
            time.sleep(0.05)
        # Set the time to PC time on next PPS
        self.usrp0.set_time_next_pps(uhd.time_spec(int(time.time()) + 1.0))
        # Sleep 1 second to ensure next PPS has come
        time.sleep(1)

        self.usrp0.set_center_freq(rf_freq, 0)
        self.usrp0.set_antenna("RX2", 0)
        self.usrp0.set_bandwidth(samp_rate, 0)
        self.usrp0.set_gain(rf_gain, 0)
        self.usrp0.set_block_alias("usrp0")
        self.rational_resampler_xxx_0 = filter.rational_resampler_ccc(
                interpolation=int_rate,
                decimation=dec_rate,
                taps=[],
                fractional_bw=0.4)
        self.qtgui_waterfall_sink_x_0_0 = qtgui.waterfall_sink_f(
            4096, #size
            window.WIN_BLACKMAN_hARRIS, #wintype
            0, #fc
            (samp_rate*int_rate/dec_rate), #bw
            "", #name
            1, #number of inputs
            None # parent
        )
        self.qtgui_waterfall_sink_x_0_0.set_update_time(0.45)
        self.qtgui_waterfall_sink_x_0_0.enable_grid(False)
        self.qtgui_waterfall_sink_x_0_0.enable_axis_labels(True)


        self.qtgui_waterfall_sink_x_0_0.set_plot_pos_half(not False)

        labels = ['', '', '', '', '',
                  '', '', '', '', '']
        colors = [3, 0, 0, 0, 0,
                  0, 0, 0, 0, 0]
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
                  1.0, 1.0, 1.0, 1.0, 1.0]

        for i in range(1):
            if len(labels[i]) == 0:
                self.qtgui_waterfall_sink_x_0_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_waterfall_sink_x_0_0.set_line_label(i, labels[i])
            self.qtgui_waterfall_sink_x_0_0.set_color_map(i, colors[i])
            self.qtgui_waterfall_sink_x_0_0.set_line_alpha(i, alphas[i])

        self.qtgui_waterfall_sink_x_0_0.set_intensity_range(-135, -100)

        self._qtgui_waterfall_sink_x_0_0_win = sip.wrapinstance(self.qtgui_waterfall_sink_x_0_0.qwidget(), Qt.QWidget)

        self.top_grid_layout.addWidget(self._qtgui_waterfall_sink_x_0_0_win, 3, 2, 1, 2)
        for r in range(3, 4):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(2, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.qtgui_freq_sink_x_1_0 = qtgui.freq_sink_f(
            1024, #size
            window.WIN_BLACKMAN_hARRIS, #wintype
            (rf_freq+demod_center), #fc
            (samp_rate*int_rate/dec_rate), #bw
            "", #name
            1,
            None # parent
        )
        self.qtgui_freq_sink_x_1_0.set_update_time(0.1)
        self.qtgui_freq_sink_x_1_0.set_y_axis((-130), (-80))
        self.qtgui_freq_sink_x_1_0.set_y_label('Relative Gain', 'dB')
        self.qtgui_freq_sink_x_1_0.set_trigger_mode(qtgui.TRIG_MODE_FREE, 0.0, 0, "")
        self.qtgui_freq_sink_x_1_0.enable_autoscale(False)
        self.qtgui_freq_sink_x_1_0.enable_grid(True)
        self.qtgui_freq_sink_x_1_0.set_fft_average(1.0)
        self.qtgui_freq_sink_x_1_0.enable_axis_labels(True)
        self.qtgui_freq_sink_x_1_0.enable_control_panel(True)
        self.qtgui_freq_sink_x_1_0.set_fft_window_normalized(False)


        self.qtgui_freq_sink_x_1_0.set_plot_pos_half(not False)

        labels = ['', '', '', '', '',
            '', '', '', '', '']
        widths = [1, 1, 1, 1, 1,
            1, 1, 1, 1, 1]
        colors = ["blue", "red", "green", "black", "cyan",
            "magenta", "yellow", "dark red", "dark green", "dark blue"]
        alphas = [1.0, 1.0, 1.0, 1.0, 1.0,
            1.0, 1.0, 1.0, 1.0, 1.0]

        for i in range(1):
            if len(labels[i]) == 0:
                self.qtgui_freq_sink_x_1_0.set_line_label(i, "Data {0}".format(i))
            else:
                self.qtgui_freq_sink_x_1_0.set_line_label(i, labels[i])
            self.qtgui_freq_sink_x_1_0.set_line_width(i, widths[i])
            self.qtgui_freq_sink_x_1_0.set_line_color(i, colors[i])
            self.qtgui_freq_sink_x_1_0.set_line_alpha(i, alphas[i])

        self._qtgui_freq_sink_x_1_0_win = sip.wrapinstance(self.qtgui_freq_sink_x_1_0.qwidget(), Qt.QWidget)
        self.top_grid_layout.addWidget(self._qtgui_freq_sink_x_1_0_win, 3, 0, 1, 2)
        for r in range(3, 4):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 2):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.fosphor_qt_sink_c_0 = fosphor.qt_sink_c()
        self.fosphor_qt_sink_c_0.set_fft_window(window.WIN_BLACKMAN_hARRIS)
        self.fosphor_qt_sink_c_0.set_frequency_range(rf_freq, samp_rate)
        self._fosphor_qt_sink_c_0_win = sip.wrapinstance(self.fosphor_qt_sink_c_0.qwidget(), Qt.QWidget)
        self.top_grid_layout.addWidget(self._fosphor_qt_sink_c_0_win, 0, 0, 3, 4)
        for r in range(0, 3):
            self.top_grid_layout.setRowStretch(r, 1)
        for c in range(0, 4):
            self.top_grid_layout.setColumnStretch(c, 1)
        self.blocks_multiply_xx_0 = blocks.multiply_vcc(1)
        self.audio_sink_0 = audio.sink(48000, 'pipewire', False)
        self.analog_sig_source_x_0 = analog.sig_source_c(samp_rate, analog.GR_COS_WAVE, (-demod_center), 1, 0, 0)
        self.Weaver_SSB_demod_0 = Weaver_SSB_demod(
            dec_rate=1,
            rf_samp_rate=(samp_rate*int_rate/dec_rate),
            sideband='upper',
            ssb_high_cutoff=24e3,
            ssb_low_cutoff=20.0,
        )


        ##################################################
        # Connections
        ##################################################
        self.connect((self.Weaver_SSB_demod_0, 0), (self.audio_sink_0, 0))
        self.connect((self.Weaver_SSB_demod_0, 0), (self.qtgui_freq_sink_x_1_0, 0))
        self.connect((self.Weaver_SSB_demod_0, 0), (self.qtgui_waterfall_sink_x_0_0, 0))
        self.connect((self.analog_sig_source_x_0, 0), (self.blocks_multiply_xx_0, 1))
        self.connect((self.blocks_multiply_xx_0, 0), (self.rational_resampler_xxx_0, 0))
        self.connect((self.rational_resampler_xxx_0, 0), (self.Weaver_SSB_demod_0, 0))
        self.connect((self.usrp0, 0), (self.blocks_multiply_xx_0, 0))
        self.connect((self.usrp0, 0), (self.fosphor_qt_sink_c_0, 0))


    def closeEvent(self, event):
        self.settings = Qt.QSettings("gnuradio/flowgraphs", "x300_with_visual_power_monitor")
        self.settings.setValue("geometry", self.saveGeometry())
        self.stop()
        self.wait()

        event.accept()

    def get_samp_rate(self):
        return self.samp_rate

    def set_samp_rate(self, samp_rate):
        self.samp_rate = samp_rate
        self.set_temperature_correction(1/(self.k*self.samp_rate)*10**(-(self.rf_gain+self.lna_gain+self.fudge_gain)/10))
        self.Weaver_SSB_demod_0.set_rf_samp_rate((self.samp_rate*self.int_rate/self.dec_rate))
        self.analog_sig_source_x_0.set_sampling_freq(self.samp_rate)
        self.fosphor_qt_sink_c_0.set_frequency_range(self.rf_freq, self.samp_rate)
        self.qtgui_freq_sink_x_1_0.set_frequency_range((self.rf_freq+self.demod_center), (self.samp_rate*self.int_rate/self.dec_rate))
        self.qtgui_waterfall_sink_x_0_0.set_frequency_range(0, (self.samp_rate*self.int_rate/self.dec_rate))
        self.usrp0.set_samp_rate(self.samp_rate)
        self.usrp0.set_bandwidth(self.samp_rate, 0)
        self.usrp0.set_bandwidth(self.samp_rate, 1)

    def get_rf_gain(self):
        return self.rf_gain

    def set_rf_gain(self, rf_gain):
        self.rf_gain = rf_gain
        self.set_temperature_correction(1/(self.k*self.samp_rate)*10**(-(self.rf_gain+self.lna_gain+self.fudge_gain)/10))
        self.usrp0.set_gain(self.rf_gain, 0)
        self.usrp0.set_gain(self.rf_gain, 1)
        self.usrp0.set_gain(self.rf_gain, 2)
        self.usrp0.set_gain(self.rf_gain, 3)

    def get_lna_gain(self):
        return self.lna_gain

    def set_lna_gain(self, lna_gain):
        self.lna_gain = lna_gain
        self.set_temperature_correction(1/(self.k*self.samp_rate)*10**(-(self.rf_gain+self.lna_gain+self.fudge_gain)/10))

    def get_k(self):
        return self.k

    def set_k(self, k):
        self.k = k
        self.set_temperature_correction(1/(self.k*self.samp_rate)*10**(-(self.rf_gain+self.lna_gain+self.fudge_gain)/10))

    def get_fudge_gain(self):
        return self.fudge_gain

    def set_fudge_gain(self, fudge_gain):
        self.fudge_gain = fudge_gain
        self.set_temperature_correction(1/(self.k*self.samp_rate)*10**(-(self.rf_gain+self.lna_gain+self.fudge_gain)/10))

    def get_temperature_correction(self):
        return self.temperature_correction

    def set_temperature_correction(self, temperature_correction):
        self.temperature_correction = temperature_correction

    def get_rf_freq(self):
        return self.rf_freq

    def set_rf_freq(self, rf_freq):
        self.rf_freq = rf_freq
        self.fosphor_qt_sink_c_0.set_frequency_range(self.rf_freq, self.samp_rate)
        self.qtgui_freq_sink_x_1_0.set_frequency_range((self.rf_freq+self.demod_center), (self.samp_rate*self.int_rate/self.dec_rate))
        self.usrp0.set_center_freq(self.rf_freq, 0)
        self.usrp0.set_center_freq(self.rf_freq, 1)
        self.usrp0.set_center_freq(self.rf_freq, 2)
        self.usrp0.set_center_freq(self.rf_freq, 3)

    def get_oversample(self):
        return self.oversample

    def set_oversample(self, oversample):
        self.oversample = oversample

    def get_output_mask(self):
        return self.output_mask

    def set_output_mask(self, output_mask):
        self.output_mask = output_mask

    def get_int_rate(self):
        return self.int_rate

    def set_int_rate(self, int_rate):
        self.int_rate = int_rate
        self.Weaver_SSB_demod_0.set_rf_samp_rate((self.samp_rate*self.int_rate/self.dec_rate))
        self.qtgui_freq_sink_x_1_0.set_frequency_range((self.rf_freq+self.demod_center), (self.samp_rate*self.int_rate/self.dec_rate))
        self.qtgui_waterfall_sink_x_0_0.set_frequency_range(0, (self.samp_rate*self.int_rate/self.dec_rate))

    def get_input_mask(self):
        return self.input_mask

    def set_input_mask(self, input_mask):
        self.input_mask = input_mask

    def get_demod_center(self):
        return self.demod_center

    def set_demod_center(self, demod_center):
        self.demod_center = demod_center
        self.analog_sig_source_x_0.set_frequency((-self.demod_center))
        self.qtgui_freq_sink_x_1_0.set_frequency_range((self.rf_freq+self.demod_center), (self.samp_rate*self.int_rate/self.dec_rate))

    def get_dec_rate(self):
        return self.dec_rate

    def set_dec_rate(self, dec_rate):
        self.dec_rate = dec_rate
        self.Weaver_SSB_demod_0.set_rf_samp_rate((self.samp_rate*self.int_rate/self.dec_rate))
        self.qtgui_freq_sink_x_1_0.set_frequency_range((self.rf_freq+self.demod_center), (self.samp_rate*self.int_rate/self.dec_rate))
        self.qtgui_waterfall_sink_x_0_0.set_frequency_range(0, (self.samp_rate*self.int_rate/self.dec_rate))

    def get_calibrator_cycle_time(self):
        return self.calibrator_cycle_time

    def set_calibrator_cycle_time(self, calibrator_cycle_time):
        self.calibrator_cycle_time = calibrator_cycle_time

    def get_R(self):
        return self.R

    def set_R(self, R):
        self.R = R




def main(top_block_cls=x300_with_visual_power_monitor, options=None):

    qapp = Qt.QApplication(sys.argv)

    tb = top_block_cls()
    snippets_main_after_init(tb)
    tb.start()
    tb.flowgraph_started.set()

    tb.show()

    def sig_handler(sig=None, frame=None):
        tb.stop()
        tb.wait()

        Qt.QApplication.quit()

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)

    timer = Qt.QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)

    qapp.exec_()

if __name__ == '__main__':
    main()
