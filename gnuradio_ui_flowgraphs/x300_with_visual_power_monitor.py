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
from PyQt5 import Qt
import sip
from gnuradio import fosphor
from gnuradio.fft import window
from PyQt5 import QtCore
from gnuradio import gr
from gnuradio.filter import firdes
import sys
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

    calibrator_control_mask = self.calibrator_mask

    self.usrp0.set_gpio_attr('FP0A', 'CTRL', 0x000, 0xFFF ^ calibrator_control_mask)  #set pins 2 and 3 manual
    self.usrp0.set_gpio_attr('FP0A', 'DDR', 0xFFF, calibrator_control_mask) #set pins 2 and 3 as output
    self.usrp0.set_gpio_attr('FP0A', 'OUT', 0x001 , calibrator_control_mask)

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
        self.rf_freq_MHz = rf_freq_MHz = 1296.1
        self.lna_gain = lna_gain = 38
        self.k = k = 1.3806e-23
        self.fudge_gain = fudge_gain = 4
        self.temperature_correction = temperature_correction = 1/(k*samp_rate)*10**(-(rf_gain+lna_gain+fudge_gain)/10)
        self.rf_freq = rf_freq = rf_freq_MHz *1e6
        self.oversample = oversample = 4
        self.calibrator_mask = calibrator_mask = 0b000000000011
        self.calibrator_cycle_time = calibrator_cycle_time = 2
        self.R = R = 50

        ##################################################
        # Blocks
        ##################################################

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
        self._rf_freq_MHz_range = qtgui.Range(1240, 1300, 0.1, 1296.1, 200)
        self._rf_freq_MHz_win = qtgui.RangeWidget(self._rf_freq_MHz_range, self.set_rf_freq_MHz, "SDR Center Frequency", "counter_slider", float, QtCore.Qt.Horizontal)
        self.top_layout.addWidget(self._rf_freq_MHz_win)
        self.fosphor_qt_sink_c_0 = fosphor.qt_sink_c()
        self.fosphor_qt_sink_c_0.set_fft_window(window.WIN_BLACKMAN_hARRIS)
        self.fosphor_qt_sink_c_0.set_frequency_range(rf_freq, samp_rate)
        self._fosphor_qt_sink_c_0_win = sip.wrapinstance(self.fosphor_qt_sink_c_0.qwidget(), Qt.QWidget)
        self.top_layout.addWidget(self._fosphor_qt_sink_c_0_win)


        ##################################################
        # Connections
        ##################################################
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
        self.fosphor_qt_sink_c_0.set_frequency_range(self.rf_freq, self.samp_rate)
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

    def get_rf_freq_MHz(self):
        return self.rf_freq_MHz

    def set_rf_freq_MHz(self, rf_freq_MHz):
        self.rf_freq_MHz = rf_freq_MHz
        self.set_rf_freq(self.rf_freq_MHz *1e6)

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
        self.usrp0.set_center_freq(self.rf_freq, 0)
        self.usrp0.set_center_freq(self.rf_freq, 1)
        self.usrp0.set_center_freq(self.rf_freq, 2)
        self.usrp0.set_center_freq(self.rf_freq, 3)

    def get_oversample(self):
        return self.oversample

    def set_oversample(self, oversample):
        self.oversample = oversample

    def get_calibrator_mask(self):
        return self.calibrator_mask

    def set_calibrator_mask(self, calibrator_mask):
        self.calibrator_mask = calibrator_mask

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
