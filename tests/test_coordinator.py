"""Coordinator regression tests with a fake HA host and serial transport.

These are isolated unit tests, not a Home Assistant or hardware integration test.
"""
import importlib
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase, mock
import sys

ROOT = Path(__file__).parents[1] / "custom_components/wisafe2"


class FakeCoordinator:
    def __init__(self, *args, **kwargs):
        self.hass = args[0]

    def async_set_updated_data(self, data):
        self.data = data


class FakeStore:
    def __init__(self, *args):
        self.saved = {}

    async def async_load(self):
        return self.saved

    def async_delay_save(self, callback, delay):
        self.saved = callback()

    async def async_save(self, data):
        self.saved = data


def module(name, **attrs):
    m = ModuleType(name)
    m.__dict__.update(attrs)
    return m


class CoordinatorTests(IsolatedAsyncioTestCase):
    def setUp(self):
        # Arrange: isolate HA dependencies rather than opening a physical port.
        fake = {
            "wisafe_test": module("wisafe_test", __path__=[str(ROOT)]),
            "serial": module("serial", Serial=object, SerialException=OSError),
            "serial.tools": module("serial.tools"),
            "serial.tools.list_ports": module("serial.tools.list_ports"),
            "homeassistant": module("homeassistant"),
            "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
            "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda f: f),
            "homeassistant.helpers": module("homeassistant.helpers", device_registry=object()),
            "homeassistant.helpers.dispatcher": module("homeassistant.helpers.dispatcher", async_dispatcher_send=mock.Mock()),
            "homeassistant.helpers.update_coordinator": module("homeassistant.helpers.update_coordinator", DataUpdateCoordinator=FakeCoordinator),
            "homeassistant.helpers.storage": module("homeassistant.helpers.storage", Store=FakeStore),
            "homeassistant.util": module("homeassistant.util", dt=SimpleNamespace(
                utcnow=lambda: datetime.now(timezone.utc), parse_datetime=datetime.fromisoformat)),
        }
        self.patch = mock.patch.dict(sys.modules, fake)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.mod = importlib.import_module("wisafe_test.coordinator")
        self.hass = SimpleNamespace(bus=SimpleNamespace(async_fire=mock.Mock()))
        self.entry = SimpleNamespace(entry_id="test", options={})
        self.c = self.mod.WiSafe2Coordinator(self.hass, self.entry, "/unused", 115200)
        self.c._serial = object()
        self.d = self.c.add_device("4A4304", "E702", "Mezzanine")

    async def test_heartbeat_is_not_alarm_evidence(self):
        # Act
        await self.c._process_line('{"heartBeat":"1"}')
        # Assert
        self.assertTrue(self.c.bridge_online)
        self.assertIsNone(self.d.is_online)
        self.assertIsNone(self.d.fire_active)

    async def test_bridge_ack_and_self_test_are_not_physical_test(self):
        # Act
        await self.c._process_line('{"type":"command_result","id":1,"command":"sound_fire","result":"accepted"}')
        await self.c._process_line('{"device":"A5B813","event":"FIRE TEST","result":"PASS"}')
        # Assert
        self.assertIsNone(self.d.last_successful_test)
        self.assertNotIn("a5b813", self.c.devices)

    async def test_physical_test_and_restart(self):
        # Act
        await self.c._process_line('{"type":"event","device":"4A4304","model":"E702","event":"FIRE_TEST","result":"PASS","battery":"OK","base":"ON"}')
        self.assertTrue(self.d.is_online)
        when = self.d.last_successful_test
        next_c = self.mod.WiSafe2Coordinator(self.hass, self.entry, "/unused", 115200)
        next_d = next_c.add_device("4a4304", "E702", "Mezzanine")
        next_c._store.saved = self.c._store.saved
        await next_c.async_restore()
        # Assert
        self.assertIsNotNone(when)
        self.assertEqual(next_d.last_successful_test, when)
        self.assertIsNone(next_d.is_online)
        self.assertFalse(next_d.fresh)
        self.assertEqual(next_d.battery_status, "OK")
        self.assertIsNone(next_d.fire_active)

    async def test_missing_then_recovery(self):
        # Arrange
        await self.c._process_line('{"type":"event","device":"4A4304","event":"STATUS","battery":"OK"}')
        last_seen = self.d.last_seen
        # Act
        await self.c._process_line('{"type":"event","device":"4A4304","event":"MISSING","base":"MISSING"}')
        # Assert
        self.assertFalse(self.d.is_online)
        self.assertEqual(self.d.last_seen, last_seen)
        # Act
        await self.c._process_line('{"type":"event","device":"4A4304","event":"STATUS","battery":"OK","base":"ON"}')
        # Assert
        self.assertTrue(self.d.is_online)
        self.assertTrue(self.d.fresh)

    async def test_emergency_survives_unrelated_event(self):
        # Act
        await self.c._process_line('{"type":"event","device":"4A4304","event":"CO_EMERGENCY"}')
        await self.c._process_line('{"type":"event","device":"4A4304","event":"SILENCE"}')
        await self.c._process_line('{"type":"event","device":"4A4304","event":"STATUS","battery":"OK"}')
        # Assert
        self.assertTrue(self.d.co_active)
        self.assertIsNone(self.d.fire_active)
        self.assertEqual(self.hass.bus.async_fire.call_args_list[0].args[1]["event_type"], "CO")

    async def test_radio_fault_and_disconnect_invalidate_live_evidence(self):
        # Arrange
        await self.c._process_line('{"type":"event","device":"4A4304","event":"STATUS","battery":"OK"}')
        # Act
        await self.c._process_line('{"type":"error","code":"radio_init_failed"}')
        # Assert
        self.assertFalse(self.c.bridge_online)
        self.assertIsNone(self.d.is_online)
        self.assertFalse(self.d.fresh)
        # Act
        await self.c._process_line('{"type":"heartbeat","radio":"ready","uptime":10}')
        # Assert
        self.assertTrue(self.c.bridge_online)
        self.assertIsNone(self.d.is_online)

    async def test_passive_command_never_writes(self):
        # Arrange
        self.c._serial = mock.Mock()
        # Act
        result = await self.c.async_test_all()
        # Assert
        self.assertFalse(result)
        self.c._serial.write.assert_not_called()

    async def test_unconfigured_emergency_not_dropped(self):
        # Act
        await self.c._process_line('{"type":"event","device":"ABCDEF","event":"FIRE_EMERGENCY"}')
        # Assert
        self.assertIn("abcdef", self.c.unconfigured_devices)
        self.assertNotIn("abcdef", self.c.devices)
        self.hass.bus.async_fire.assert_called_once()

    async def test_serial_read_error_reopens_port(self):
        # Arrange
        first = mock.Mock()
        first.read.side_effect = OSError("disconnected")
        second = mock.Mock()
        def read_again(size):
            self.c._running = False
            return b'{"heartBeat":"2"}\n'
        second.read.side_effect = read_again
        self.c._serial = first
        self.c._running = True
        self.c._open_serial_connection = mock.Mock(return_value=second)
        async def run_executor(fn, *args):
            return fn(*args)
        self.hass.async_add_executor_job = run_executor
        # Act
        with mock.patch.object(self.mod.asyncio, "sleep", new=mock.AsyncMock()):
            await self.c._async_read_serial()
        # Assert
        first.close.assert_called_once()
        self.c._open_serial_connection.assert_called_once()
        self.assertEqual(self.c.reconnects, 1)
        self.assertTrue(self.c.bridge_online)
        self.assertIsNone(self.d.is_online)

    async def test_activity_gap_does_not_keep_detector_fresh(self):
        # Arrange
        with mock.patch.object(self.mod, "monotonic", return_value=1):
            await self.c._process_line('{"device":"4A4304","battery":"OK","base":"ON"}')
        # Act
        with mock.patch.object(self.mod, "monotonic", return_value=100):
            await self.c._process_line('{"heartBeat":"2"}')
            # Assert
            self.assertTrue(self.c.bridge_online)
            self.assertIsNone(self.d.is_online)
            self.assertFalse(self.d.fresh)
            self.assertEqual(self.c.max_gap_seconds, 99)

    async def test_session_change_preserves_split_emergency(self):
        # Arrange - each session boundary shares a read with the next frame.
        for boundary in (
            b'{"type":"bridge","event":"startup","protocol":2,"radio":"ready"}',
            b'{"type":"error","code":"radio_init_failed"}',
            b'{"type":"heartbeat","radio":"ready","uptime":42}',
        ):
            with self.subTest(boundary=boundary):
                await self.c._process_line('{"heartBeat":"1"}')
                self.d.fire_active = None
                chunks = [boundary + b'\n{"type":"event","device":"4A',
                          b'4304","event":"FIRE_EMERGENCY"}\n']
                # Act: process each read exactly as the serial reader does.
                for chunk in chunks:
                    for line in self.c._frame_buffer.feed(chunk):
                        await self.c._process_line(line.decode())
                # Assert: the detector report survives intact.
                self.assertTrue(self.d.fire_active)
                self.assertEqual(self.c.rejected["invalid frame"], 0)

    async def test_transport_loss_discards_partial_frame(self):
        # Arrange - the old port closed halfway through a message.
        self.c._frame_buffer.feed(b'{"device":"4A')
        # Act: a new serial stream starts with a complete heartbeat.
        self.c._invalidate_transport()
        frames = self.c._frame_buffer.feed(b'{"heartBeat":"2"}\n')
        # Assert: bytes from different connections never mix.
        self.assertEqual(frames, [b'{"heartBeat":"2"}'])

    async def test_supervision_persists_across_protocols(self):
        # Arrange - real readings followed by the legacy D2 representation.
        await self.c._process_line('{"device":"4A4304","event":"TEST","result":"PASS","battery":"LOW","base":"ON"}')
        seen = self.d.last_seen
        await self.c._process_line('{"device":"4A4304","event":"MISSING","base":"MISSING","battery":"MISSING"}')
        # Act - restore on a new coordinator and receive only a bridge heartbeat.
        c = self.mod.WiSafe2Coordinator(self.hass, self.entry, "/unused", 115200)
        d = c.add_device("4a4304")
        c._serial = object()
        c._store.saved = self.c._store.saved
        await c.async_restore()
        await c._process_line('{"type":"heartbeat","radio":"ready"}')
        # Assert - no false recovery and no replay of the missing event.
        self.assertIs(d.is_online, False)
        self.assertEqual(d.missing_since, self.d.missing_since)
        self.assertIsNotNone(d.missing_since)
        self.assertEqual((d.last_seen, d.battery_status, d.base_status), (seen, "LOW", "ON"))
        self.hass.bus.async_fire.assert_called_once()
        # Act - receive an actual detector report.
        await c._process_line('{"type":"event","device":"4A4304","event":"TEST","result":"PASS"}')
        # Assert - recovery persists without implying a fire all-clear.
        self.assertTrue(d.is_online)
        self.assertFalse(c._store.saved["4a4304"]["missing"])
        self.assertIsNone(d.missing_since)
        self.assertIsNone(d.fire_active)

    async def test_upgrade_old_missing_record(self):
        # Arrange - previous Store schema with no missing timestamp.
        self.c._store.saved = {"4a4304": {"last_event": "MISSING", "fire_active": True}}
        # Act - reload and reconnect.
        await self.c.async_restore()
        self.c._invalidate_session()
        await self.c._process_line('{"heartBeat":"2"}')
        # Assert - retain both warnings without inventing a timestamp.
        self.assertTrue(self.d.missing and self.d.fire_active)
        self.assertIsNone(self.d.missing_since)
        self.assertIs(self.d.is_online, False)

    async def test_cleanup_and_rediscovery(self):
        # Arrange - include genuine, shared and user-disabled records.
        migration = importlib.import_module("wisafe_test.cleanup")
        keys = migration.LEGACY_IDS | {"4a4304", "707401", "abcdef", "bridge"}
        devices = mock.Mock()
        entities = mock.Mock()
        devices.devices = {k: SimpleNamespace(id=k, identifiers={("wisafe2", k)},
            config_entries={"test"}, disabled_by="integration", connections=set()) for k in keys}
        entities.entities = {k: SimpleNamespace(device_id=k, entity_id=k, unique_id=k+"_base",
            platform="wisafe2", config_entry_id="test") for k in keys}
        devices.devices["a5813"].disabled_by = "user"
        devices.devices["ab813"].config_entries.add("second")
        entities.entities["a5b81"].platform = "other"
        self.c._stored = {k: {} for k in keys}
        self.entry.options["auto_discover"] = True
        # Act - migrate and receive a retired ID with emergency evidence.
        migration.cleanup(self.entry, self.c, devices, entities)
        self.c._save_history()
        await self.c._process_line('{"device":"efa5b8","event":"FIRE EMERGENCY"}')
        # Assert - no enrolment, but emergency evidence still dispatches.
        expected = {"a5b13", "a5b813", "efa5b8"}
        self.assertEqual(self.c.retired, expected)
        self.assertEqual(set(self.c._stored["_retired"]), expected)
        self.assertTrue(expected.isdisjoint(self.c._stored))
        self.assertNotIn("efa5b8", self.c.devices)
        self.hass.bus.async_fire.assert_called_once()
        for op in (devices.async_remove_device, entities.async_remove):
            self.assertEqual({call.args[0] for call in op.call_args_list}, expected)

    def test_registry_bridge_link(self):
        # Arrange - emulate keyword-only registry APIs across HA releases.
        legacy = SimpleNamespace(async_get_or_create=lambda *, via_device: via_device)
        modern = SimpleNamespace(async_get_or_create=lambda *, via_device_id, via_device=None: via_device_id)
        # Act - register each detector using the shared parent selector.
        results = [r.async_get_or_create(**self.mod.bridge_link(r, "parent-id"))
                   for r in (legacy, modern)]
        # Assert - use identifiers on older HA and prefer the registry ID on newer HA.
        self.assertEqual(results, [("wisafe2", "bridge"), "parent-id"])

    async def prepare_controls(self):
        import json
        self.entry.options["active_control"] = True
        self.c._running = True
        self.c._serial = mock.Mock()
        await self.c._process_line('{"type":"heartbeat","radio":"ready"}')

        async def executor(write):
            payload = write()
            return payload

        def transmit(payload):
            request = json.loads(payload)
            self.assertTrue(payload.endswith(b"\n"))
            self.c.receive_result("command_result", dict(request, id=-1, result="accepted"))
            self.assertFalse(self.c.pending[2].done())
            self.c.receive_result("command_result", dict(request, result=self.reply))
            return len(payload)

        self.reply = "accepted"
        self.c._serial.write.side_effect = transmit
        self.hass.async_add_executor_job = executor

    async def test_control_pairing_and_sound(self):
        # Arrange - a ready Protocol 2 radio.
        await self.prepare_controls()
        # Act - receive bridge acknowledgements.
        sound = await self.c.send_control("sound_fire")
        self.reply = "paired"
        pairing = await self.c.send_control("pairing_state")
        # Assert - no physical detector test is fabricated.
        self.assertEqual((sound, pairing), ("accepted", "paired"))
        self.assertIsNone(self.d.last_successful_test)
        self.assertEqual(self.c._serial.write.call_count, 2)

    async def test_control_gates(self):
        # Arrange - start ready and opt out.
        await self.prepare_controls()
        self.entry.options["active_control"] = False
        # Act - attempt passive, unsupported, busy, offline and legacy writes.
        with self.assertRaises(ValueError):
            await self.c.send_control("sound_fire")
        self.entry.options["active_control"] = True
        for command in ("pairing", "emergency", "7~"):
            with self.assertRaises(ValueError):
                await self.c.send_control(command)
        self.c.pending = object()
        self.assertFalse(self.c.controls_ready)
        self.c.pending = None
        for frame in ('{"type":"heartbeat","radio":"not_ready"}', '{"heartBeat":"1"}'):
            await self.c._process_line(frame)
            with self.assertRaises(ValueError):
                await self.c.send_control("sound_co")
        # Assert - no bytes written.
        self.c._serial.write.assert_not_called()

    async def test_one_time_silence(self):
        # Arrange - a manual request scoped to one user and command.
        await self.prepare_controls()
        issue = lambda: self.c.request_confirmation("silence_fire", "admin")
        # Act - reject wrong user, command, stale session and expired code.
        for command, user in (("silence_fire", "other"), ("silence_co", "admin")):
            with self.assertRaises(ValueError):
                await self.c.send_control(command, user, issue())
        code = issue()
        self.c.reset_controls()
        with self.assertRaises(ValueError):
            await self.c.send_control("silence_fire", "admin", code)
        with mock.patch("wisafe_test.control.monotonic", return_value=0):
            code = issue()
        with mock.patch("wisafe_test.control.monotonic", return_value=31):
            with self.assertRaises(ValueError):
                await self.c.send_control("silence_fire", "admin", code)
        code = issue()
        await self.c.send_control("silence_fire", "admin", code)
        # Assert - only one confirmed request succeeds, replay fails.
        with self.assertRaises(ValueError):
            await self.c.send_control("silence_fire", "admin", code)
        self.c._serial.write.assert_called_once()

    async def test_no_retry_or_false_success(self):
        # Arrange - a timed out radio and a malformed frame.
        await self.prepare_controls()
        self.reply = "timeout"
        # Act - process both.
        await self.c._process_line("corrupt")
        with self.assertRaises(ValueError):
            await self.c.send_control("sound_combined")
        # Assert - one write and diagnostic evidence.
        self.assertEqual(self.c.invalid_reasons["invalid JSON"], 1)
        self.assertEqual(self.c.last_command["result"], "timeout")
        self.assertIsNone(self.c.pending)
        self.c._serial.write.assert_called_once()
