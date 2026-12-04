"""Tests for entry migration and the options update listener."""

import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.vanmoof import _async_update_listener, async_migrate_entry
from custom_components.vanmoof.const import (
    CONF_KEY,
    CONF_USER_KEY_ID,
    CONF_VERIFIED_KEY,
)
from custom_components.vanmoof.coordinator import key_fingerprint


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_entry_keeps_its_key_as_proven(self):
        hass = Mock()
        entry = Mock(
            version=1,
            minor_version=1,
            data={CONF_KEY: "key", CONF_USER_KEY_ID: 1},
        )
        self.assertTrue(await async_migrate_entry(hass, entry))
        kwargs = hass.config_entries.async_update_entry.call_args.kwargs
        self.assertEqual(kwargs["minor_version"], 2)
        self.assertEqual(kwargs["data"][CONF_KEY], "key")
        self.assertEqual(
            kwargs["data"][CONF_VERIFIED_KEY], key_fingerprint("key", 1)
        )

    async def test_current_entry_is_left_alone(self):
        hass = Mock()
        entry = Mock(version=1, minor_version=2, data={})
        self.assertTrue(await async_migrate_entry(hass, entry))
        hass.config_entries.async_update_entry.assert_not_called()

    async def test_refuses_a_downgrade(self):
        hass = Mock()
        entry = Mock(version=2, minor_version=1, data={})
        self.assertFalse(await async_migrate_entry(hass, entry))
        hass.config_entries.async_update_entry.assert_not_called()


class UpdateListenerTests(unittest.IsolatedAsyncioTestCase):
    def make(self, options, loaded_options):
        hass = Mock()
        hass.config_entries.async_reload = AsyncMock()
        entry = Mock(options=options, runtime_data=Mock(options=loaded_options))
        return hass, entry

    async def test_recording_a_verified_key_does_not_reload(self):
        hass, entry = self.make({"scan_interval": 5}, {"scan_interval": 5})
        await _async_update_listener(hass, entry)
        hass.config_entries.async_reload.assert_not_awaited()

    async def test_changed_options_reload(self):
        hass, entry = self.make({"scan_interval": 10}, {"scan_interval": 5})
        await _async_update_listener(hass, entry)
        hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)
