"""Temporary exclusive access for the local Nano updater."""
import asyncio

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN


def register(hass):
    if hass.services.has_service(DOMAIN, "nano"):
        return
    lock = asyncio.Lock()

    async def resume(c, token):
        if getattr(c, "maintenance", None) != token:
            raise HomeAssistantError("No matching Nano maintenance session")
        try:
            if not await c.async_start():
                raise HomeAssistantError("Reconnect failed. Reload WiSafe2")
        finally:
            c.maintenance = None

    async def expire(c, token):
        async with lock:
            if getattr(c, "maintenance", None) == token:
                await resume(c, token)

    async def handle(call):
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if not user or not user.is_admin:
                raise HomeAssistantError("Administrator required")
        async with lock:
            entries = hass.data[DOMAIN]
            if len(entries) != 1:
                raise HomeAssistantError("Expected one loaded WiSafe2 bridge")
            c = next(iter(entries.values()))
            action = call.data.get("action")
            token = call.data.get("token")
            if action in ("pause", "resume"):
                if not isinstance(token, str) or len(token) != 32:
                    raise HomeAssistantError("Missing maintenance token")
                if action == "pause":
                    if (getattr(c, "maintenance", None) or not c.bridge_online
                            or c.protocol_version != 1 or c.serial_port != call.data.get("port")):
                        raise HomeAssistantError("Expected a live legacy bridge on the selected port")
                    c.maintenance = token
                    hass.loop.call_later(180, lambda: hass.async_create_task(expire(c, token)))
                    await c.async_stop()
                    await c.async_refresh()
                else:
                    await resume(c, token)
            elif action != "status":
                raise HomeAssistantError("Unknown Nano action")
            return dict(port=c.serial_port, protocol=c.protocol_version,
                        firmware=c.firmware_version, online=c.bridge_online,
                        radio=c.radio_ready, paused=bool(getattr(c, "maintenance", None)))

    async def confirm(call):
        if not call.context.user_id or call.context.parent_id:
            raise HomeAssistantError("Manual confirmation required")
        user = await hass.auth.async_get_user(call.context.user_id)
        if not user or not user.is_admin:
            raise HomeAssistantError("Administrator required")
        command = call.data.get("command")
        if command not in ("silence_fire", "silence_co") or len(hass.data[DOMAIN]) != 1:
            raise HomeAssistantError("Select one silence command on a single bridge")
        c = next(iter(hass.data[DOMAIN].values()))
        try:
            await c.send_control(command, user.id, call.data.get("code"))
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    hass.services.async_register(DOMAIN, "confirm_silence", confirm)
    hass.services.async_register(DOMAIN, "nano", handle, supports_response=SupportsResponse.ONLY)
