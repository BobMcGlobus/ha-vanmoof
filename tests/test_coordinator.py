"""Tests for Bluetooth failures and key-source handling."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from bleak.exc import BleakError
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.vanmoof import coordinator


class BluetoothFailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Mock()
        self.client.disconnect = AsyncMock()
        self.client.clear_cache = AsyncMock(return_value=True)
        self.sx3 = Mock()
        self.sx3.authenticate = AsyncMock()
        self.connect = AsyncMock(return_value=self.client)
        patches = (
            patch.object(
                coordinator.bluetooth,
                "async_ble_device_from_address",
                return_value=Mock(),
            ),
            patch.object(coordinator, "establish_connection", self.connect),
            patch.object(coordinator, "SX3Client", return_value=self.sx3),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_bike(self, source):
        entry = Mock()
        entry.data = {
            coordinator.CONF_ADDRESS: "AA:BB:CC:DD:EE:FF",
            coordinator.CONF_KEY: "key",
            coordinator.CONF_USER_KEY_ID: 1,
        }
        if source is not None:
            entry.data[coordinator.CONF_KEY_SOURCE] = source
        entry.options = {}
        with patch.object(
            coordinator.DataUpdateCoordinator, "__init__", return_value=None
        ):
            bike = coordinator.VanMoofCoordinator(Mock(), entry)
        bike.hass = Mock()
        bike._back_off = Mock()
        bike._restore_interval = Mock()
        return bike

    async def test_manual_and_legacy_failures_preserve_original_threshold(self):
        for source in ("manual", None):
            with self.subTest(source=source):
                bike = self.make_bike(source)
                action = AsyncMock(side_effect=BleakError("Unlikely error"))
                for _ in range(2):
                    with self.assertRaises(UpdateFailed):
                        await bike._with_client(action)
                self.assertEqual(action.await_count, 4)

                self.connect.side_effect = BleakError("connection timeout")
                with self.assertRaisesRegex(UpdateFailed, "connection timeout"):
                    await bike._with_client(action)
                self.connect.side_effect = None

                with self.assertRaises(ConfigEntryAuthFailed):
                    await bike._with_client(action)
                self.assertEqual(action.await_count, 5)

    async def test_successful_manual_poll_suppresses_later_reauth(self):
        bike = self.make_bike("manual")
        bike._read_all = AsyncMock(return_value=Mock())
        await bike._async_update_data()
        bike._read_all.side_effect = BleakError("Unlikely error")

        for _ in range(4):
            with self.assertRaises(UpdateFailed):
                await bike._async_update_data()
        self.assertEqual(bike._read_all.await_count, 9)

    async def test_account_key_never_reauthenticates_for_gatt_errors(self):
        bike = self.make_bike("cloud")
        action = AsyncMock(side_effect=BleakError("Unlikely error"))
        for _ in range(6):
            with self.assertRaisesRegex(UpdateFailed, "Unlikely error"):
                await bike._with_client(action)
        self.assertEqual(action.await_count, 12)
        self.assertEqual(self.client.clear_cache.await_count, 12)
        self.assertEqual(self.client.disconnect.await_count, 12)
        self.assertFalse(bike.connection_active)

        action.side_effect = None
        action.return_value = "bike data"
        self.assertEqual(await bike._with_client(action), "bike data")
