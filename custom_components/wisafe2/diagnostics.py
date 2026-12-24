"""Read-only diagnostic snapshot. No serial requests are sent."""
from .const import DOMAIN


async def async_get_config_entry_diagnostics(hass, entry):
    c = hass.data[DOMAIN][entry.entry_id]
    return {
        "protocol": c.protocol_version,
        "firmware": c.firmware_version,
        "radio_ready": c.radio_ready,
        "bridge_online": c.bridge_online,
        "rejections": dict(c.rejected),
        "recent_frames": list(c.recent_frames),
        "max_gap_seconds": c.max_gap_seconds,
        "reconnects": c.reconnects,
        "monitoring_mode": "passive",
    }
