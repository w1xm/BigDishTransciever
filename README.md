# w1xm realtime sdr UI
repository for nice UI/associated control scripts for an sdr for the microwave operating position/bigdish capable of handling realtime audio or linking into WSJTX and other programs

Also needs to talk to w1xm-radar-1 for sequencing when being used with bigdish

## bigdish_ssb — half-duplex SSB transceiver application

Two processes linked by ZMQ (endpoints in `config/bigdish_ssb.toml`):

```
python -m bigdish_ssb.flowgraph [--sim]       # headless GNU Radio transceiver
python -m bigdish_ssb.ui [--no-sequencer]     # PyQt operator UI
```

or via the wrappers in `scripts/` (`run_flowgraph.sh`, `run_ui.sh`, and
`run_bench.sh` which launches the full no-hardware stack: sim flowgraph +
bench-mode UI).

### Architecture

* **Flowgraph process** (`bigdish_ssb/flowgraph/`): mic → AGC → Weaver SSB
  mod → 48 kHz→1.25 Msps resampler → offset mixer → `ptt_burst_gate`
  (tagged bursts drive the X300 ATR on the shared TX/RX port) → USRP; and
  USRP → offset mixer → resampler → Weaver demod → speakers. Serves three
  ZMQ endpoints: REP control (JSON commands), PUB status
  (`status`/`burst`/`event` topics, 1 Hz heartbeat), PUB raw float32 FFT
  frames (~20 fps). `--sim` swaps the USRP for a software loopback so the
  whole stack runs with zero hardware.
* **UI process** (`bigdish_ssb/ui/`): sequencer sidebar (connect / auth /
  take control), pyqtgraph spectrum + waterfall with double-click tune,
  radio controls, audio device pickers (probed on the flowgraph host), and
  a PTT button plus a global PTT key (`[ui] ptt_key`, default F13 — foot
  pedals that enumerate as HID keyboards work directly).
* The sequencer protocol client is **imported from the sibling
  BigDish_Sequencing checkout** (`[sequencer] client_path`), never copied,
  so its safety semantics stay in sync with the server.

### TX safety chain

`RadioController` (`bigdish_ssb/ui/radio_controller.py`) is the single
choke point — button, pedal, and any future rigctld front-end all call it:

1. PTT press → `request_tx()` to the sequencer; the SDR is keyed **only
   after** the dish confirms `rf_path == TX` and `tx_inhibit == false`.
2. PTT release → the SDR is unkeyed **first** (urgent ZMQ message, wait
   for the burst-end event), then the dish is asked to return to RX.
3. Any sequencer fault/demotion/disconnect, or loss of the flowgraph
   heartbeat, triggers an immediate emergency unkey and a FAULT state that
   the operator must acknowledge.
4. Flowgraph-side dead man: while keyed the UI refreshes PTT every 200 ms;
   the flowgraph unkeys itself after 750 ms of silence (UI crash, link
   loss), and the burst gate's `max_burst_secs` (120 s) is the final
   backstop.
5. `--no-sequencer` **bench mode** (direct keying, loudly bannered) is for
   dummy-load bench work only; there is deliberately no runtime toggle.

### Testing without hardware

```
# DSP correctness (Weaver mod/demod loopback, sideband rejection):
conda run -n radioconda python -m pytest tests/

# ZMQ plane + watchdog (against a running `--sim` flowgraph):
conda run -n radioconda python scripts/poke_flowgraph.py

# UI state machine, offscreen (against a running `--sim` flowgraph):
QT_QPA_PLATFORM=offscreen conda run -n radioconda python scripts/ui_smoke_test.py

# Full sequencer integration (also needs
#   ws_server.py --mock --port 8799 --users <users.json> from BigDish_Sequencing;
#   create users.json with gen_password.py, account test/test1234):
QT_QPA_PLATFORM=offscreen conda run -n radioconda python scripts/ui_sequencer_test.py ws://127.0.0.1:8799
```

### Hardware bring-up checklist (bench, dummy load)

1. RX only: run flowgraph without `--sim`, compare audio/waterfall against
   `gnuradio_ui_flowgraphs/1296_forced_rx_with_48KHz_audio.grc`.
2. TX keying: bench-mode PTT into a dummy load; verify ATR switching,
   check the SSB mask and key clicks on a spectrum analyser (tune
   `[radio] ramp_ms` if needed).
3. Mic levels: set `[radio] mic_gain` / AGC drive so voice peaks stay
   under the limiter; set `tx_drive` for clean DAC output.
4. End-to-end with the real sequencer: full connect→auth→init→PTT flow,
   then pull the network cable mid-TX (must unkey < 1 s) and `kill -9`
   the UI mid-TX (flowgraph watchdog must unkey).

### Future extension points (designed for, not yet built)

* **rigctld/CAT for WSJT-X**: a small TCP server speaking hamlib NET
  rigctl that calls `RadioController.ptt_press("rigctld")` /
  `set_dial_freq()` — prior art in
  `~/Downloads/gnuradio-master/dsheen/ssb_transceiver/`.
* **WSJT-X audio**: point `[audio] mic_device`/`speaker_device` at a
  pipewire virtual sink/source pair.
* **FP0A forced-RX GPIO**: `[usrp] gpio_control = true` puts pin0 under
  ATR control (forced-RX asserted in RX/idle, released during TX) with
  pin1 as a confirm input, matching the wiring of the old
  `1296_forced_rx` graphs. Off by default — current TX-capable feeds
  don't use it; verify polarity on the bench before enabling for a feed
  that does.

### Regenerating the Weaver DSP blocks

The canonical sources are the GRC files in
`gnu_radio_components/mod_and_demod/`; the generated Python committed in
`bigdish_ssb/flowgraph/` is refreshed with:

```
grcc -o bigdish_ssb/flowgraph gnu_radio_components/mod_and_demod/Weaver_SSB_mod.grc
grcc -o bigdish_ssb/flowgraph gnu_radio_components/mod_and_demod/Weaver_SSB_demod.grc
```
