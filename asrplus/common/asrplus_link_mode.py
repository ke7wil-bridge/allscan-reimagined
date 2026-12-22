"""AllStar link modes for ASRPlus node links (Monitor, Local Monitor, Permanent).

These mirror ASR's own connection buttons: Connect (transceive), Monitor
(listen only), Local Monitor (hear this node's audio only) and the Permanent
variant of each. The signed command carries only a fixed word; the
Asterisk link number is chosen here, never taken from the caller.
"""
from __future__ import annotations

TRANSCEIVE = "transceive"
MODES = frozenset({TRANSCEIVE, "monitor", "local-monitor"})

# (mode, permanent) -> app_rpt "ilink" function number, as ASR/AllScan use.
_CONNECT = {
    (TRANSCEIVE, False): "3", (TRANSCEIVE, True): "13",
    ("monitor", False): "2", ("monitor", True): "12",
    ("local-monitor", False): "8", ("local-monitor", True): "18",
}
DISCONNECT = "11"


def clean(value: object, action: str) -> str:
    """Return the validated mode word; "" means the default (transceive)."""
    if value is None or value == "" or value == TRANSCEIVE:
        return ""
    if not isinstance(value, str) or value not in MODES:
        raise ValueError("invalid link mode")
    if action != "connect":
        raise ValueError("a link mode only applies when connecting")
    return value


def ilink_code(action: str, link_mode: str, permanent: bool) -> str:
    """The app_rpt ilink number for a connect/disconnect request."""
    if action == "disconnect":
        return DISCONNECT
    return _CONNECT[(link_mode or TRANSCEIVE, bool(permanent))]
