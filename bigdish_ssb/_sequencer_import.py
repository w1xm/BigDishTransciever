"""Import shim for the BigDish sequencer client library.

The client (sequencer_client.py) lives in the BigDish_Sequencing repo and is
deliberately imported from there rather than vendored: it encodes safety
semantics (pessimistic tx_inhibit, request throttling, reconnect rules) that
must not silently diverge from the server.

Long-term fix: make BigDish_Sequencing/client pip-installable.
"""

import pathlib
import sys


def import_sequencer_client(client_path: str):
    """Return the sequencer_client module, extending sys.path if needed."""
    try:
        import sequencer_client
        return sequencer_client
    except ImportError:
        pass
    path = pathlib.Path(client_path).expanduser()
    if not (path / "sequencer_client.py").exists():
        raise ImportError(
            f"sequencer_client.py not found at {path}; set [sequencer] "
            f"client_path in the config to your BigDish_Sequencing/client dir")
    sys.path.append(str(path))
    import sequencer_client
    return sequencer_client
