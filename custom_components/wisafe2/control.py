"""Single-flight Protocol 2 requests. No retries or background commands."""
import asyncio
import json
import secrets
from time import monotonic

SOUND = {"sound_fire", "sound_co", "sound_combined"}
SILENCE = {"silence_fire", "silence_co"}
ALLOWED = SOUND | SILENCE | {"pairing_state"}


class Controls:
    def init_controls(self):
        self.pending = None
        self.confirmation = None
        self.last_command = None
        self.sequence = secrets.randbelow(65536)

    @property
    def controls_ready(self):
        return (self.config_entry.options.get("active_control") is True
                and self._running and self.bridge_online and self.protocol_version == 2
                and self.radio_ready is True and not getattr(self, "maintenance", None)
                and self.pending is None)

    def reset_controls(self):
        self.confirmation = None
        if self.pending and not self.pending[2].done():
            self.pending[2].set_result("disconnected")

    def request_confirmation(self, command, user):
        if not user or command not in SILENCE or not self.controls_ready:
            raise ValueError("Manual control unavailable")
        code = secrets.token_hex(3)
        self.confirmation = (command, user, code, monotonic() + 30)
        return code

    def receive_result(self, kind, data):
        if not self.pending or kind not in ("command_result", "error"):
            return
        seq, command, future = self.pending
        if future.done() or type(data.get("id")) is not int or data["id"] != seq:
            return
        if kind == "error":
            future.set_result("error")
        elif data.get("command") == command:
            result = data.get("result")
            valid = ("paired", "unpaired") if command == "pairing_state" else ("accepted",)
            future.set_result(result if result in (*valid, "timeout") else "invalid_result")

    async def send_control(self, command, user=None, code=None):
        if not self.controls_ready or command not in ALLOWED:
            raise ValueError("Protocol 2 controls disabled, offline or busy")
        confirmation, self.confirmation = self.confirmation, None
        if command in SILENCE and (not confirmation or confirmation[:3] != (command, user, code)
                                   or monotonic() >= confirmation[3]):
            raise ValueError("Press the matching silence button first and confirm within 30 seconds")
        self.sequence = (self.sequence + 1) % 65536
        seq = self.sequence
        payload = (json.dumps({"command": command, "id": seq}, separators=(",", ":")) + "\n").encode()
        future = asyncio.get_running_loop().create_future()
        self.pending = (seq, command, future)
        result = "interrupted"
        port = self._serial

        def write():
            if self._serial is not port or future.done() or not self._running:
                return 0
            return port.write(payload)

        try:
            if await self.hass.async_add_executor_job(write) != len(payload):
                result = "short_write"
            else:
                result = await asyncio.wait_for(future, 5)
        except asyncio.TimeoutError:
            result = "timeout"
        except OSError:
            result = "write_error"
        finally:
            future.cancel()
            self.pending = None
            self.last_command = {"command": command, "id": seq, "result": result}
            self.async_set_updated_data(await self._async_update_data())
        if result not in ("accepted", "paired", "unpaired"):
            raise ValueError(f"{command}: {result}. Delivery unconfirmed")
        return result
