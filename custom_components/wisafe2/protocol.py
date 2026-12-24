"""Passive serial decoder for C19HOP legacy JSON and NikNakk Protocol 2.

Wire format: https://github.com/NikNakk/fireangel-pro-connected-component/blob/main/firmware/docs/serial-protocol-v2.md
No negotiation or radio commands are emitted.
"""
from __future__ import annotations

import json
import re

MAX_LINE = 4096
HEX_ID = re.compile(r"[0-9a-fA-F]{6}")
HEX_MODEL = re.compile(r"[0-9a-fA-F]{4}")
EVENTS = {
    "FIRE_TEST": "FIRE TEST", "CO_TEST": "CARBON MONOXIDE TEST",
    "FIRE_EMERGENCY": "FIRE EMERGENCY",
    "CO_EMERGENCY": "CARBON MONOXIDE EMERGENCY",
    "STATUS": "STATUS", "TEST": "TEST", "EMERGENCY": "EMERGENCY",
    "SILENCE": "SILENCE", "MISSING": "MISSING",
    "FIRE TEST": "FIRE TEST", "CARBON MONOXIDE TEST": "CARBON MONOXIDE TEST",
    "FIRE EMERGENCY": "FIRE EMERGENCY",
    "CARBON MONOXIDE EMERGENCY": "CARBON MONOXIDE EMERGENCY",
}


class LineBuffer:
    """Assemble LF-terminated frames with bounded memory and resynchronisation."""

    def __init__(self):
        self.pending = bytearray()
        self.discarding = False
        self.overflows = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        lines = []
        for byte in chunk:
            if byte == 10:
                if not self.discarding and self.pending:
                    lines.append(bytes(self.pending).rstrip(b"\r"))
                self.pending.clear()
                self.discarding = False
            elif not self.discarding:
                if len(self.pending) >= MAX_LINE:
                    self.pending.clear()
                    self.discarding = True
                    self.overflows += 1
                else:
                    self.pending.append(byte)
        return lines


def decode(line: str) -> tuple[int, str, dict]:
    """Return protocol, message category and normalised payload.

    Raise ValueError for invalid frames. Unknown event enums are not interpreted
    as clear or emergency events. Unknown fields are not used for state.
    """
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    if "type" in obj:
        version = 2
        kind = obj["type"]
        if kind not in ("bridge", "heartbeat", "event", "status", "command_result", "error"):
            raise ValueError("unknown message type")
        if "protocol" in obj and obj["protocol"] != 2:
            raise ValueError("unsupported protocol")
        if kind != "event":
            if kind in ("bridge", "heartbeat", "status") and obj.get("radio") not in ("ready", "not_ready"):
                raise ValueError("invalid radio state")
            return version, kind, obj
    else:
        version = 1
        if "heartBeat" in obj:
            if str(obj["heartBeat"]) not in tuple(str(i) for i in range(10)):
                raise ValueError("invalid legacy heartbeat")
            return version, "heartbeat", obj
        kind = "event"
    device = obj.get("device")
    if not isinstance(device, str) or not HEX_ID.fullmatch(device):
        raise ValueError("invalid device ID")
    out = {"device": device.lower()}
    model = obj.get("model")
    if isinstance(model, str) and HEX_MODEL.fullmatch(model):
        out["model"] = model.upper()
    event = obj.get("event")
    if isinstance(event, str) and event.upper() in EVENTS:
        out["event"] = EVENTS[event.upper()]
    for key, allowed in (
        ("battery", ("OK", "LOW", "MISSING")),
        ("base", ("ON", "OFF", "MISSING")),
        ("result", ("PASS", "FAIL")),
    ):
        val = obj.get(key)
        if isinstance(val, str) and val.upper() in allowed:
            out[key] = val.upper()
    if not any(key in out for key in ("event", "base", "battery")):
        raise ValueError("no recognised detector data")
    return version, kind, out
