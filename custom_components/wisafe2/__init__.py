"""WiSafe2 FireAngel Bridge integration for Home Assistant."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    DOMAIN,
    CONF_SERIAL_PORT,
    CONF_BAUD_RATE,
    DEFAULT_BAUD_RATE,
    PLATFORMS,
)
from .cleanup import LEGACY_IDS, cleanup
from .coordinator import WiSafe2Coordinator, bridge_link

_LOGGER = logging.getLogger(__name__)

PLATFORMS_LIST: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up WiSafe2 FireAngel Bridge from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    # Create coordinator
    coordinator = WiSafe2Coordinator(
        hass,
        entry,
        entry.data[CONF_SERIAL_PORT],
        entry.data.get(CONF_BAUD_RATE, DEFAULT_BAUD_RATE),
    )

    # Add configured devices
    devices = entry.options.get("devices", [])
    excluded = {coordinator.bridge_radio_id}
    if coordinator.bridge_radio_id == "a5b813":
        excluded.update(key for key in LEGACY_IDS if len(key) != 6)
    valid = [d for d in devices if d["device_id"].lower() not in excluded]
    if len(valid) != len(devices):
        hass.config_entries.async_update_entry(entry, options={**entry.options, "devices": valid})
    for device_config in valid:
        coordinator.add_device(
            device_id=device_config["device_id"],
            model_id=device_config.get("model"),
            name=device_config.get("name"),
        )

    await coordinator.async_restore()

    # Store coordinator
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Register the bridge device
    device_registry = dr.async_get(hass)
    cleanup(entry, coordinator, device_registry, er.async_get(hass))
    coordinator._save_history()
    if coordinator.retired:
        await coordinator._store.async_save(coordinator._stored)
    bridge = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "bridge")},
        manufacturer="FireAngel / DIY",
        model="WiSafe2 Bridge",
        name="WiSafe2 Bridge",
        sw_version="1.0.0",
    )

    coordinator.bridge_registry_id = bridge.id

    # Register alarm devices
    for device_id, device in coordinator.devices.items():
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            manufacturer="FireAngel",
            model=device.name or "Unknown Model",
            name=device.name or f"WiSafe2 Alarm {device_id}",
            **bridge_link(device_registry, bridge.id),
        )

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS_LIST)

    # Listen for options updates
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    # Start receiving only after configured entities exist.
    if not await coordinator.async_start():
        await hass.config_entries.async_unload_platforms(entry, PLATFORMS_LIST)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        return False

    async def shutdown(event):
        await coordinator.async_stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))

    # Perform first refresh
    await coordinator.async_refresh()
    from .maintenance import register
    register(hass)

    return True


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    if getattr(coordinator, "_suppress_reload", False):
        coordinator._suppress_reload = False
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if getattr(hass.data[DOMAIN][entry.entry_id], "maintenance", None):
        return False
    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS_LIST)

    if unload_ok:
        # Stop coordinator
        coordinator: WiSafe2Coordinator = hass.data[DOMAIN][entry.entry_id]
        await coordinator.async_stop()
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old entry."""
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    if config_entry.version == 1:
        # Future migrations go here
        pass

    return True
