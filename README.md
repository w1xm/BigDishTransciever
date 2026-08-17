# w1xm realtime sdr UI
repository for nice UI/associated control scripts for an sdr for the microwave 
operating position/bigdish capable of handling realtime audio or linking into 
WSJTX and other programs. Currently this is a bit cluttered, the core modulators 
are hand designed, the surrounding wrapper and UI framework were done with Claude. 
For the most part, this all seems to be working well at this point, but there are 
still occasional timing glitches. The codebase as a whole has not been thoroughly 
hand checked yet.

For use with WSJTX (on debian 12), take a look at `config/asound-bigdish.conf` and 
do what it says. that will provide a set of audio pipes that can be selected in both 
WSJT-X and the UI program here so they talk to each other. Eventually I will figure 
out how to make this more seamless.

--dsheen 2026/08/16

## bigdish_ssb — half-duplex SSB transceiver application

Two processes linked by ZMQ (endpoints in `config/bigdish_ssb.toml`):

```
python -m bigdish_ssb.flowgraph [--sim]       # headless GNU Radio transceiver
python -m bigdish_ssb.ui [--no-sequencer]     # PyQt operator UI
```

or via the wrappers in `scripts/` (`run_flowgraph.sh`, `run_ui.sh`, 
`run_stack.sh`, and `run_bench.sh`). 

`run_stack.sh` launches both programs and kills both of them gracefully 
on exit.

`run_bench.sh` launches the full no-hardware stack: sim flowgraph +
bench-mode UI). It will run without the radio or acess to bigdish. 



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
  BigDish_Sequencing checkout** (`[sequencer] client_path`).
* **Rigctl Server** (`bigdish_ssb/ui/rigctl_server.py`) provides a very 
  basic rigctl interface to allow WSJTX to talk to the program. Note we lie 
  about the PTT timing in this interface so it doesn't reflect the actual 
  state change delay. 

### TX safety chain

`RadioController` (`bigdish_ssb/ui/radio_controller.py`) is the single
choke point — button, pedal, and rigctld front-end all call it:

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


### Future extension points (designed for, not yet built)

* **WSJT-X audio**: point `[audio] mic_device`/`speaker_device` at a
  pipewire virtual sink/source pair.
* **FP0A forced-RX GPIO**: `[usrp] gpio_control = true` puts pin0 under
  ATR control (forced-RX asserted in RX/idle, released during TX) with
  pin1 as a confirm input, matching the wiring of the old
  `1296_forced_rx` graphs. Off by default — current TX-capable feeds
  don't use it; verify polarity on the bench before enabling for a feed
  that does.

### Regenerating the Weaver DSP blocks

The original sources are the GRC files in
`gnu_radio_components/mod_and_demod/`; the generated Python committed in
`bigdish_ssb/flowgraph/` is refreshed with:

```
grcc -o bigdish_ssb/flowgraph gnu_radio_components/mod_and_demod/Weaver_SSB_mod.grc
grcc -o bigdish_ssb/flowgraph gnu_radio_components/mod_and_demod/Weaver_SSB_demod.grc
```
