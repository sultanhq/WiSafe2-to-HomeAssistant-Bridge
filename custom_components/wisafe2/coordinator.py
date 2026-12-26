"""Data coordinator for WiSafe2 FireAngel Bridge."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections import Counter, deque
from time import monotonic
from datetime import datetime, timedelta
from typing import Any

import serial
import serial.tools.list_ports

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.storage import Store
from .control import Controls
from .protocol import LineBuffer, decode
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    HEARTBEAT_TIMEOUT,
    CMD_TEST_CO,
    CMD_TEST_SMOKE,
    CMD_TEST_ALL,
    CMD_EMERGENCY_CO,
    CMD_EMERGENCY_SMOKE,
    CMD_SILENCE_CO,
    CMD_SILENCE_SMOKE,
    CMD_GET_PAIRING,
    CMD_START_PAIRING,
    DEVICE_MODELS,
    DEVICE_TYPE_BRIDGE,
)

_LOGGER = logging.getLogger(__name__)


def bridge_link(registry, bridge_id: str) -> dict:
    """Choose the supported parent argument before mutating the registry."""
    if "via_device_id" in inspect.signature(registry.async_get_or_create).parameters:
        return {"via_device_id": bridge_id}
    return {"via_device": (DOMAIN, "bridge")}


def get_serial_ports() -> list[str]:
    """Get list of available serial ports."""
    ports = serial.tools.list_ports.comports()
    return [port.device for port in ports]


class WiSafe2Device:
    """Represents a WiSafe2 device."""

    def __init__(self, device_id: str, model_id: str | None = None) -> None:
        """Initialize the device."""
        self.device_id = device_id
        self.model_id = model_id
        self.name: str | None = None
        self.location: str | None = None
        self.device_type: str | None = None
        self.last_seen: datetime | None = None
        self.battery_status: str = "unknown"
        self.base_status: str = "unknown"
        self.last_event: str | None = None
        self.last_test_result: str | None = None
        self.is_online: bool | None = None
        self.missing = False
        self.missing_since = None
        self.fresh = False
        self.last_successful_test: datetime | None = None
        self.fire_active: bool | None = None
        self.co_active: bool | None = None

        if model_id:
            model_id_upper = model_id.upper()
            if model_id_upper in DEVICE_MODELS:
                model_info = DEVICE_MODELS[model_id_upper]
                self.name = model_info["name"]
                self.device_type = model_info["type"]

    def update_from_message(self, data: dict[str, Any]) -> None:
        """Update device state from a parsed message."""
        self.last_seen = dt_util.utcnow()
        self.missing = False
        self.missing_since = None
        self.fresh = True
        self.is_online = True

        if "battery" in data:
            self.battery_status = data["battery"]

        if "base" in data:
            self.base_status = data["base"]

        if "event" in data:
            self.last_event = data["event"]

        if "test_result" in data:
            self.last_test_result = data["test_result"]


class WiSafe2Coordinator(Controls, DataUpdateCoordinator):
    """Coordinator to manage WiSafe2 bridge communication."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        serial_port: str,
        baud_rate: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=5),
        )
        self.config_entry = config_entry
        self.serial_port = serial_port
        self.baud_rate = baud_rate
        self._serial: serial.Serial | None = None
        self._devices: dict[str, WiSafe2Device] = {}
        self._bridge_online = False
        self._last_heartbeat: datetime | None = None
        self._read_task: asyncio.Task | None = None
        self._running = False
        self._raw_data: str | None = None
        self._last_message: str | None = None
        self._suppress_reload = False
        self.protocol_version: int | None = None
        self.firmware_version: str | None = None
        self.radio_ready: bool | None = None
        self._last_activity: float | None = None
        self.bridge_radio_id = str(config_entry.options.get("bridge_radio_id", "a5b813")).lower()
        self.rejected = Counter()
        self.invalid_reasons = Counter()
        self.init_controls()
        self.recent_frames = deque(maxlen=32)
        self.unconfigured_devices: dict[str, str | None] = {}
        self._store = Store(hass, 1, f"wisafe2.{config_entry.entry_id}")
        self._stored: dict = {}
        self.retired = set()
        self._stop = asyncio.Event()
        self._frame_buffer = LineBuffer()
        self._last_gap_seconds: float | None = None
        self.max_gap_seconds = 0.0
        self.reconnects = 0

        # Create bridge device
        self._bridge_device = WiSafe2Device("bridge", None)
        self._bridge_device.name = "WiSafe2 Bridge"
        self._bridge_device.device_type = DEVICE_TYPE_BRIDGE

    @property
    def bridge_online(self) -> bool:
        """Return if bridge is online."""
        return (
            self._serial is not None
            and self._last_activity is not None
            and monotonic() - self._last_activity < HEARTBEAT_TIMEOUT
            and self.radio_ready is not False
        )

    @property
    def devices(self) -> dict[str, WiSafe2Device]:
        """Return all discovered devices."""
        return self._devices

    @property
    def bridge_device(self) -> WiSafe2Device:
        """Return the bridge device."""
        return self._bridge_device

    @property
    def raw_data(self) -> str | None:
        """Return raw serial data."""
        return self._raw_data

    @property
    def last_message(self) -> str | None:
        """Return last parsed message."""
        return self._last_message

    async def async_start(self) -> bool:
        """Open the port and start passive receiving."""
        try:
            self._serial = await self.hass.async_add_executor_job(
                self._open_serial_connection
            )
        except Exception as err:
            _LOGGER.error("Failed to connect to WiSafe2 bridge: %s", err)
            return False
        self._stop.clear()
        self._running = True
        self._read_task = self.hass.async_create_background_task(
            self._async_read_serial(), "WiSafe2 serial reader")
        return True

    async def async_restore(self) -> None:
        """Restore historical evidence, never live connectivity or clear status."""
        self._stored = await self._store.async_load() or {}
        self.retired = set(self._stored.get("_retired", [])) - self.devices.keys()
        for device in self.devices.values():
            saved = self._stored.get(device.device_id, {})
            device.missing = saved.get("missing", saved.get("last_event") == "MISSING") is True
            if device.missing:
                device.is_online = False
            for key in ("last_seen", "last_successful_test", "missing_since"):
                value = saved.get(key)
                if isinstance(value, str):
                    setattr(device, key, dt_util.parse_datetime(value))
            for key in ("battery_status", "base_status", "last_event", "last_test_result"):
                value = saved.get(key)
                if isinstance(value, str):
                    setattr(device, key, value)
            for key in ("fire_active", "co_active"):
                if saved.get(key) is True:
                    setattr(device, key, True)

    def _save_history(self) -> None:
        for device in self.devices.values():
            record = {key: getattr(device, key) for key in (
                "battery_status", "base_status", "last_event", "last_test_result",
                "fire_active", "co_active", "missing")}
            for key in ("last_seen", "last_successful_test", "missing_since"):
                value = getattr(device, key)
                record[key] = value.isoformat() if value else None
            self._stored[device.device_id] = record
        self._stored["_retired"] = sorted(self.retired)
        # Copy the mapping so a later update cannot mutate an in-flight save.
        self._store.async_delay_save(lambda: self._stored.copy(), 5)

    def _open_serial_connection(self) -> serial.Serial:
        return serial.Serial(port=self.serial_port, baudrate=self.baud_rate,
                             timeout=0.1, write_timeout=1, exclusive=True)

    def _invalidate_transport(self) -> None:
        """Discard pending bytes only when the serial stream ends."""
        self._frame_buffer = LineBuffer()
        self._invalidate_session()

    def _invalidate_session(self) -> None:
        """Keep bytes already buffered after the session boundary."""
        self._last_activity = None
        self.reset_controls()
        self._last_heartbeat = None
        self.radio_ready = None
        self.protocol_version = None
        self.firmware_version = None
        for device in self.devices.values():
            device.fresh = False
            device.is_online = False if device.missing else None

    async def async_stop(self) -> None:
        self._running = False
        self._stop.set()
        self.reset_controls()
        # Read has a short timeout; allow the worker to finish before closing.
        if self._read_task:
            await self._read_task
        if self._serial:
            await self.hass.async_add_executor_job(self._serial.close)
            self._serial = None
        await self._store.async_save(self._stored)
        self._invalidate_transport()

    async def _async_read_serial(self) -> None:
        backoff = 1
        while self._running:
            try:
                if self._serial is None:
                    self._serial = await self.hass.async_add_executor_job(
                        self._open_serial_connection)
                    self.reconnects += 1
                chunk = await self.hass.async_add_executor_job(self._serial.read, 256)
            except (serial.SerialException, OSError) as err:
                _LOGGER.warning("WiSafe2 serial connection failed: %s", err)
                port, self._serial = self._serial, None
                if port:
                    try:
                        await self.hass.async_add_executor_job(port.close)
                    except (serial.SerialException, OSError):
                        pass
                self._invalidate_transport()
                self.async_set_updated_data(await self._async_update_data())
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 10)
                continue
            if chunk:
                backoff = 1
                previous = self._frame_buffer.overflows
                for raw in self._frame_buffer.feed(chunk):
                    try:
                        line = raw.decode("utf-8")
                        await self._process_line(line)
                    except UnicodeDecodeError:
                        self.rejected["invalid UTF-8"] += 1
                    except Exception:
                        self.rejected["processing error"] += 1
                        _LOGGER.exception("Failed to process WiSafe2 frame")
                self.rejected["oversize frame"] += self._frame_buffer.overflows - previous

    async def _process_line(self, line: str) -> None:
        self._raw_data = line
        try:
            version, kind, data = decode(line)
        except (ValueError, TypeError) as err:
            self.rejected["invalid frame"] += 1
            self.invalid_reasons["invalid JSON" if isinstance(err, json.JSONDecodeError) else str(err)[:64]] += 1
            _LOGGER.debug("Rejected WiSafe2 frame: %s", err)
            return
        if self.protocol_version is not None and version != self.protocol_version:
            self._invalidate_session()
        self.protocol_version = version
        # An unsolicited startup is a new radio session.
        if (kind == "bridge" and data.get("event") == "startup") or (
            kind == "error" and data.get("code") == "radio_init_failed"
        ):
            self._invalidate_session()
            self.protocol_version = version
        now = monotonic()
        if self._last_activity is not None:
            self._last_gap_seconds = now - self._last_activity
            self.max_gap_seconds = max(self.max_gap_seconds, self._last_gap_seconds)
            if self._last_gap_seconds >= HEARTBEAT_TIMEOUT:
                self.reset_controls()
                for device in self.devices.values():
                    device.fresh = False
                    device.is_online = False if device.missing else None
        self._last_activity = now
        if data.get("radio") in ("ready", "not_ready"):
            self.radio_ready = data["radio"] == "ready"
        if kind == "error" and data.get("code") == "radio_init_failed":
            self.radio_ready = False
        if self.radio_ready is False:
            self.reset_controls()
            for device in self.devices.values():
                device.fresh = False
                device.is_online = False if device.missing else None
        if kind == "heartbeat":
            self._last_heartbeat = dt_util.utcnow()
        if kind in ("bridge", "status") and isinstance(data.get("firmware"), str):
            self.firmware_version = data["firmware"][:64]
        self._bridge_online = self.bridge_online
        self._bridge_device.last_seen = dt_util.utcnow()
        self._last_message = line
        self.receive_result(kind, data)
        self.recent_frames.append({"received": dt_util.utcnow().isoformat(), "frame": line})
        if kind == "event":
            await self._handle_json_message(data)
        self.async_set_updated_data(await self._async_update_data())

    async def _handle_json_message(self, data: dict[str, Any]) -> None:
        device_id = data["device"]
        if device_id == self.bridge_radio_id:
            # Legacy bridge-generated test PASS is not physical detector evidence.
            return
        if device_id not in self._devices:
            # FireAngle-style observer: do not silently enrol unidentified radios.
            if len(self.unconfigured_devices) < 128:
                self.unconfigured_devices[device_id] = data.get("model")
            if (self.config_entry.options.get("auto_discover", False)
                    and device_id not in self.retired and data.get("event") != "MISSING"):
                self.add_device(device_id, data.get("model"))
                await self._async_auto_add_device(device_id, data.get("model"))
                self.unconfigured_devices.pop(device_id, None)
            else:
                # Never drop emergency evidence solely because the ID is unfamiliar.
                if "EMERGENCY" in data.get("event", ""):
                    await self._handle_device_event(WiSafe2Device(device_id, data.get("model")),
                                                    data["event"], data)
                return
        device = self._devices[device_id]
        event = data.get("event", "")
        if not event and "MISSING" in (data.get("battery"), data.get("base")):
            return
        if event == "MISSING":
            # A supervision report is not proof the missing detector transmitted.
            device.fresh = False
            device.last_event = event
            if not device.missing:
                device.missing_since = dt_util.utcnow()
            device.missing = True
        else:
            device.update_from_message(data)
        if data.get("model") and not device.model_id:
            device.model_id = data["model"]
            info = DEVICE_MODELS.get(device.model_id)
            if info:
                device.device_type = info["type"]
        if event:
            await self._handle_device_event(device, event, data)
        self._save_history()

    async def _handle_device_event(
        self, device: WiSafe2Device, event: str, data: dict[str, Any]
    ) -> None:
        """Handle a specific device event.

        Event strings from Arduino:
        - "FIRE TEST", "CARBON MONOXIDE TEST", "TEST"
        - "FIRE EMERGENCY", "CARBON MONOXIDE EMERGENCY"
        - "SILENCE"
        - "MISSING"
        """
        event_upper = event.upper()

        # Test events
        if "TEST" in event_upper:
            result = data.get("result", "unknown")
            device.last_test_result = f"{event}: {result}"
            if result == "PASS" and event_upper in ("FIRE TEST", "CARBON MONOXIDE TEST", "TEST"):
                device.last_successful_test = dt_util.utcnow()
            device.last_event = event
            _LOGGER.info(
                "Test result from %s: %s - %s",
                device.device_id,
                event,
                result,
            )

        # Emergency events
        elif "EMERGENCY" in event_upper:
            device.last_event = event
            event_type = ("FIRE" if event_upper == "FIRE EMERGENCY" else
                          "CO" if event_upper == "CARBON MONOXIDE EMERGENCY" else "UNKNOWN")
            if event_type == "FIRE":
                device.fire_active = True
            elif event_type == "CO":
                device.co_active = True
            _LOGGER.warning(
                "EMERGENCY from %s: %s",
                device.device_id,
                event,
            )
            # Fire an event for automations
            self.hass.bus.async_fire(
                f"{DOMAIN}_emergency",
                {
                    "device_id": device.device_id,
                    "event_type": event_type,
                    "event": event,
                    "device_name": device.name,
                    "location": device.location,
                },
            )

        # Silence events
        elif "SILENCE" in event_upper:
            device.last_event = event
            # Silence does not prove absence of smoke or CO.
            _LOGGER.info("Silence from %s", device.device_id)

        # Missing device events
        elif "MISSING" in event_upper:
            device.last_event = event
            device.is_online = False
            _LOGGER.warning("Device %s reported as missing", device.device_id)
            self.hass.bus.async_fire(
                f"{DOMAIN}_device_missing",
                {
                    "device_id": device.device_id,
                    "device_name": device.name,
                },
            )

        else:
            # Unknown event type, just store it
            device.last_event = event
            _LOGGER.debug("Unknown event from %s: %s", device.device_id, event)

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from the bridge."""
        # Check if bridge is still online
        if not self.bridge_online and self._bridge_online:
            self._bridge_online = False
            self._bridge_device.is_online = False
            for device in self.devices.values():
                device.fresh = False
                device.is_online = False if device.missing else None
            _LOGGER.warning("WiSafe2 bridge appears offline")

        return {
            "bridge_online": self.bridge_online,
            "devices": {
                device_id: {
                    "name": device.name,
                    "model_id": device.model_id,
                    "device_type": device.device_type,
                    "battery_status": device.battery_status,
                    "base_status": device.base_status,
                    "last_event": device.last_event,
                    "last_test_result": device.last_test_result,
                    "last_seen": device.last_seen.isoformat() if device.last_seen else None,
                    "is_online": device.is_online,
                }
                for device_id, device in self._devices.items()
            },
        }

    async def async_send_command(self, command: str) -> bool:
        """Send a command to the bridge."""
        _LOGGER.warning("WiSafe2 is in passive monitoring mode; command blocked")
        return False

    async def async_test_co(self) -> bool:
        """Send CO test command."""
        return await self.async_send_command(CMD_TEST_CO)

    async def async_test_smoke(self) -> bool:
        """Send smoke test command."""
        return await self.async_send_command(CMD_TEST_SMOKE)

    async def async_test_all(self) -> bool:
        """Send test all command."""
        return await self.async_send_command(CMD_TEST_ALL)

    async def async_emergency_co(self) -> bool:
        """Send CO emergency command."""
        return await self.async_send_command(CMD_EMERGENCY_CO)

    async def async_emergency_smoke(self) -> bool:
        """Send smoke emergency command."""
        return await self.async_send_command(CMD_EMERGENCY_SMOKE)

    async def async_silence_co(self) -> bool:
        """Send CO silence command."""
        return await self.async_send_command(CMD_SILENCE_CO)

    async def async_silence_smoke(self) -> bool:
        """Send smoke silence command."""
        return await self.async_send_command(CMD_SILENCE_SMOKE)

    async def async_get_pairing(self) -> bool:
        """Send get pairing status command."""
        return await self.async_send_command(CMD_GET_PAIRING)

    async def async_start_pairing(self) -> bool:
        """Send start pairing command."""
        return await self.async_send_command(CMD_START_PAIRING)

    def add_device(
        self,
        device_id: str,
        model_id: str | None = None,
        name: str | None = None,
    ) -> WiSafe2Device:
        """Manually add a device."""
        device_id = device_id.lower()
        if device_id not in self._devices:
            device = WiSafe2Device(device_id, model_id)
            if name:
                device.name = name
            self._devices[device_id] = device
        else:
            device = self._devices[device_id]
            if name:
                device.name = name
            if model_id:
                device.model_id = model_id
                model_id_upper = model_id.upper()
                if model_id_upper in DEVICE_MODELS:
                    model_info = DEVICE_MODELS[model_id_upper]
                    if not device.name or device.name == f"WiSafe2 Alarm {device_id}":
                        device.name = name or model_info["name"]
                    device.device_type = model_info["type"]
        return device

    async def _async_auto_add_device(self, device_id: str, model_id: str | None) -> None:
        """Auto-add a discovered device to config entry options and notify platforms."""
        device = self._devices[device_id]
        
        # Register the device in the Home Assistant Device Registry
        device_registry = dr.async_get(self.hass)
        device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            manufacturer="FireAngel",
            model=device.name or "Unknown Model",
            name=device.name or f"WiSafe2 Alarm {device_id}",
            **bridge_link(device_registry, self.bridge_registry_id),
        )
        
        # Dispatch signal to platforms to dynamically create entities
        async_dispatcher_send(
            self.hass,
            f"{DOMAIN}_device_added_{self.config_entry.entry_id}",
            device,
        )
        
        # Save configured devices to entry options for persistence
        current_devices = list(self.config_entry.options.get("devices", []))
        if not any(d["device_id"] == device_id for d in current_devices):
            new_device_config = {
                "device_id": device_id,
                "model": model_id,
                "name": f"WiSafe2 Alarm {device_id}",
            }
            current_devices.append(new_device_config)
            new_options = {**self.config_entry.options, "devices": current_devices}
            
            # Set suppress flag to prevent entry reload
            self._suppress_reload = True
            
            # Update options
            self.hass.config_entries.async_update_entry(
                self.config_entry, options=new_options
            )
