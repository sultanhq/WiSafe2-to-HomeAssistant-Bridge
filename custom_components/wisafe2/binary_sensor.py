"""Binary sensor platform for WiSafe2 FireAngel Bridge."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ATTR_DEVICE_ID, DEVICE_TYPE_SMOKE, DEVICE_TYPE_CO, DEVICE_TYPE_HEAT
from .coordinator import WiSafe2Coordinator, WiSafe2Device


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up WiSafe2 binary sensors from a config entry."""
    coordinator: WiSafe2Coordinator = hass.data[DOMAIN][config_entry.entry_id]

    entities: list[BinarySensorEntity] = []

    # Bridge connectivity
    entities.append(WiSafe2BridgeConnectivitySensor(coordinator, config_entry))

    # Device sensors
    for device_id, device in coordinator.devices.items():
        entities.extend([
            WiSafe2DeviceConnectivitySensor(coordinator, config_entry, device),
            WiSafe2DeviceProblemSensor(coordinator, config_entry, device),
        ])

        # Add smoke sensor for smoke/heat devices
        if device.device_type in [DEVICE_TYPE_SMOKE, DEVICE_TYPE_HEAT, None]:
            entities.append(
                WiSafe2DeviceSmokeSensor(coordinator, config_entry, device)
            )

        # Add CO sensor for CO devices
        if device.device_type in [DEVICE_TYPE_CO, None]:
            entities.append(
                WiSafe2DeviceCOSensor(coordinator, config_entry, device)
            )

    async_add_entities(entities)

    @callback
    def async_add_device_binary_sensors(device: WiSafe2Device) -> None:
        """Add binary sensors for a newly discovered device."""
        entities = [
            WiSafe2DeviceConnectivitySensor(coordinator, config_entry, device),
            WiSafe2DeviceProblemSensor(coordinator, config_entry, device),
        ]

        # Add smoke sensor for smoke/heat devices
        if device.device_type in [DEVICE_TYPE_SMOKE, DEVICE_TYPE_HEAT, None]:
            entities.append(
                WiSafe2DeviceSmokeSensor(coordinator, config_entry, device)
            )

        # Add CO sensor for CO devices
        if device.device_type in [DEVICE_TYPE_CO, None]:
            entities.append(
                WiSafe2DeviceCOSensor(coordinator, config_entry, device)
            )

        async_add_entities(entities)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{DOMAIN}_device_added_{config_entry.entry_id}",
            async_add_device_binary_sensors,
        )
    )


class WiSafe2BridgeConnectivitySensor(CoordinatorEntity, BinarySensorEntity):
    """Bridge connectivity binary sensor."""

    _attr_has_entity_name = True
    _attr_name = "Connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{config_entry.entry_id}_bridge_connectivity"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "bridge")},
        )

    @property
    def is_on(self) -> bool:
        """Return true if bridge is connected."""
        return self.coordinator.bridge_online


class WiSafe2DeviceBinarySensorBase(CoordinatorEntity, BinarySensorEntity):
    """Base class for device binary sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
        device: WiSafe2Device,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._device = device
        self._config_entry = config_entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.device_id)},
            manufacturer="FireAngel",
            model=device.name or "Unknown Model",
            name=device.name or f"WiSafe2 Alarm {device.device_id}",
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        return {
            ATTR_DEVICE_ID: self._device.device_id,
            "bridge_online": self.coordinator.bridge_online,
            "heard_this_session": self._device.fresh,
            "last_seen": self._device.last_seen.isoformat() if self._device.last_seen else None,
            "reported_missing": self._device.missing,
            "last_known_connectivity": ("missing" if self._device.missing else
                                        "seen" if self._device.last_seen else "unknown"),
            "missing_since": self._device.missing_since.isoformat() if self._device.missing_since else None,
        }


class WiSafe2DeviceConnectivitySensor(WiSafe2DeviceBinarySensorBase):
    """Device connectivity binary sensor."""

    _attr_name = "Connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
        device: WiSafe2Device,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device)
        self._attr_unique_id = f"{device.device_id}_connectivity"

    @property
    def is_on(self) -> bool | None:
        """Return true if device is connected."""
        return self._device.is_online if self.coordinator.bridge_online else None


class WiSafe2DeviceProblemSensor(WiSafe2DeviceBinarySensorBase):
    """Device problem binary sensor."""

    _attr_name = "Problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
        device: WiSafe2Device,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device)
        self._attr_unique_id = f"{device.device_id}_problem"

    @property
    def is_on(self) -> bool | None:
        """Return true if device has a problem."""
        # Problem if low battery, off base, or failed test
        battery_low = self._device.battery_status.lower() == "low"
        off_base = self._device.base_status.lower() in ["off", "removed", "off_base", "missing"]
        test_failed = (
            self._device.last_test_result
            and "fail" in self._device.last_test_result.lower()
        )
        if battery_low or off_base or test_failed or self._device.is_online is False:
            return True
        # No complete supervision or live positive evidence: do not claim healthy.
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        attrs = super().extra_state_attributes
        problems = ["Reported missing"] if self._device.missing else []
        if self._device.battery_status.lower() == "low":
            problems.append("Low Battery")
        if self._device.base_status.lower() in ["off", "removed", "off_base", "missing"]:
            problems.append("Off Base")
        if (
            self._device.last_test_result
            and "fail" in self._device.last_test_result.lower()
        ):
            problems.append("Test Failed")
        attrs["problems"] = problems
        return attrs


class WiSafe2DeviceSmokeSensor(WiSafe2DeviceBinarySensorBase):
    """Device smoke/fire alarm binary sensor."""

    _attr_name = "Smoke"
    _attr_device_class = BinarySensorDeviceClass.SMOKE

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
        device: WiSafe2Device,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device)
        self._attr_unique_id = f"{device.device_id}_smoke"
        if device.device_type == DEVICE_TYPE_HEAT:
            self._attr_name = "Heat"
            self._attr_device_class = BinarySensorDeviceClass.HEAT

    @property
    def is_on(self) -> bool | None:
        """Report received emergency evidence; silence is not an all-clear."""
        return self._device.fire_active


class WiSafe2DeviceCOSensor(WiSafe2DeviceBinarySensorBase):
    """Device CO alarm binary sensor."""

    _attr_name = "Carbon Monoxide"
    _attr_device_class = BinarySensorDeviceClass.CO

    def __init__(
        self,
        coordinator: WiSafe2Coordinator,
        config_entry: ConfigEntry,
        device: WiSafe2Device,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, config_entry, device)
        self._attr_unique_id = f"{device.device_id}_co"

    @property
    def is_on(self) -> bool | None:
        """Report received emergency evidence; silence is not an all-clear."""
        return self._device.co_active
