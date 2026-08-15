"""BigDish SSB transceiver application.

Two processes linked by ZMQ:
  python -m bigdish_ssb.flowgraph [--sim]      headless GNU Radio SSB transceiver
  python -m bigdish_ssb.ui [--no-sequencer]    PyQt operator UI + sequencer client
"""
