"""Narrow migration for the legacy a5b813 bridge installation."""

from .const import DOMAIN

LEGACY_IDS = frozenset({"a5b13", "a5b81", "a5b813", "a5813", "ab813", "efa5b8"})


def cleanup(entry, coordinator, devices, entities):
    """Remove only integration-disabled, exclusively owned alarm records."""
    if coordinator.bridge_radio_id != "a5b813":
        return
    protected = set(coordinator.devices)
    for device in list(devices.devices.values()):
        if (device.config_entries != {entry.entry_id}
                or device.disabled_by != "integration"
                or len(device.identifiers) != 1 or device.connections):
            continue
        domain, key = next(iter(device.identifiers))
        if domain != DOMAIN or key.lower() not in LEGACY_IDS - protected:
            continue
        rows = [e for e in entities.entities.values() if e.device_id == device.id]
        if any(e.platform != DOMAIN or e.config_entry_id != entry.entry_id
               or not e.unique_id.lower().startswith(key.lower() + "_") for e in rows):
            continue
        for row in rows:
            entities.async_remove(row.entity_id)
        devices.async_remove_device(device.id)
        coordinator.retired.add(key.lower())
        for stored in list(coordinator._stored):
            if stored.lower() == key.lower():
                del coordinator._stored[stored]
