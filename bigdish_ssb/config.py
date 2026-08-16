"""Configuration shared by the flowgraph and UI processes.

Loaded from a TOML file (default: config/bigdish_ssb.toml at the repo root,
overridable with --config). Every section has usable defaults so the app can
run with no config file at all (sim/bench development).
"""

from __future__ import annotations

import dataclasses
import pathlib
import tomllib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "bigdish_ssb.toml"


@dataclasses.dataclass
class UsrpConfig:
    addr: str = "172.25.14.11"
    center_freq: float = 1296.0e6
    samp_rate: float = 1.25e6
    rx_gain: float = 20.0
    tx_gain: float = 2.0
    # Hard ceiling on TX gain: the UI slider tops out here and the flowgraph
    # clamps any set_tx_gain to it, so a stray command can't overdrive the PA.
    max_tx_gain: float = 3.0
    clock_source: str = "external"
    # Front-panel GPIO TX/RX control (FP0A pin0 out under ATR, pin1 confirm
    # in). Not used by the current TX-capable feeds; kept for future feeds
    # that need a hardware forced-RX line. Verify polarity before relying
    # on it.
    gpio_control: bool = False


@dataclasses.dataclass
class RadioConfig:
    sideband: str = "upper"
    # "speech": mic -> AGC -> limiter -> mod (voice).
    # "linear": AGC bypassed (USB-D/LSB-D). A speech leveller pumps on the
    # constant-envelope tones digital modes use and its recovery transient
    # lands inside the transmission, so digital wants a straight path.
    tx_processing: str = "speech"
    ssb_low_cutoff: float = 20.0
    ssb_high_cutoff: float = 3.0e3
    max_burst_secs: float = 120.0
    time_margin: float = 15e-3
    ramp_ms: float = 2.0
    tx_drive: float = 0.7
    mic_gain: float = 1.0
    af_gain: float = 1.0


@dataclasses.dataclass
class AudioConfig:
    samp_rate: int = 48000
    # pipewire device names; "" = system default. For WSJT-X, point these at a
    # virtual sink/source pair.
    mic_device: str = ""
    speaker_device: str = ""
    # Opt-in: create the bigdish_tx/bigdish_rx null sinks at startup so
    # WSJT-X has stable endpoints (see bigdish_ssb/virtual_audio.py). OFF by
    # default because it reroutes RX audio through bigdish_rx and back out
    # via a loopback — worth it for digital modes, needless risk for voice.
    virtual_devices: bool = False


@dataclasses.dataclass
class ZmqConfig:
    control: str = "tcp://127.0.0.1:5601"
    status: str = "tcp://127.0.0.1:5602"
    fft: str = "tcp://127.0.0.1:5603"
    # audio-band monitor spectra: mic input (post mic-gain) and demodulated
    # RX audio (pre AF gain). Separate sockets because the two taps live in
    # different clock domains (sound card vs USRP/throttle).
    mic_fft: str = "tcp://127.0.0.1:5604"
    spk_fft: str = "tcp://127.0.0.1:5605"


@dataclasses.dataclass
class FftConfig:
    size: int = 2048
    rate_fps: float = 20.0
    audio_size: int = 1024


@dataclasses.dataclass
class SequencerConfig:
    uri: str = "ws://172.25.15.11:8765"
    user: str = ""
    client_path: str = "~/Projects/BigDish_Sequencing/client"


@dataclasses.dataclass
class UiConfig:
    ptt_key: str = "F13"
    waterfall_rows: int = 512
    # Hamlib NET rigctl (CAT) server for WSJT-X etc.; 0 disables it.
    rigctl_port: int = 4532


@dataclasses.dataclass
class Config:
    usrp: UsrpConfig = dataclasses.field(default_factory=UsrpConfig)
    radio: RadioConfig = dataclasses.field(default_factory=RadioConfig)
    audio: AudioConfig = dataclasses.field(default_factory=AudioConfig)
    zmq: ZmqConfig = dataclasses.field(default_factory=ZmqConfig)
    fft: FftConfig = dataclasses.field(default_factory=FftConfig)
    sequencer: SequencerConfig = dataclasses.field(default_factory=SequencerConfig)
    ui: UiConfig = dataclasses.field(default_factory=UiConfig)


_SECTIONS = {f.name: f.type for f in dataclasses.fields(Config)}


def load_config(path: str | pathlib.Path | None = None) -> Config:
    """Load config from TOML, falling back to defaults for anything absent.

    Unknown keys are rejected so a typo in the config file fails loudly
    instead of silently running with a default.
    """
    if path is None:
        path = DEFAULT_CONFIG_PATH
        if not pathlib.Path(path).exists():
            return Config()
    path = pathlib.Path(path).expanduser()
    with open(path, "rb") as f:
        raw = f.read()
    data = tomllib.loads(raw.decode())

    cfg = Config()
    for section, values in data.items():
        if section not in _SECTIONS:
            raise ValueError(f"{path}: unknown config section [{section}]")
        target = getattr(cfg, section)
        valid = {f.name for f in dataclasses.fields(target)}
        for key, value in values.items():
            if key not in valid:
                raise ValueError(f"{path}: unknown key '{key}' in [{section}]")
            setattr(target, key, value)
    return cfg
