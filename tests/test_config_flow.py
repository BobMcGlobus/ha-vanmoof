"""Tests for recording the source of VanMoof credentials."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from custom_components.vanmoof.config_flow import VanMoofConfigFlow
from custom_components.vanmoof.const import (
    CONF_KEY,
    CONF_KEY_SOURCE,
    CONF_USER_KEY_ID,
    KEY_SOURCE_CLOUD,
    KEY_SOURCE_MANUAL,
)

ACCOUNT_BIKE = {
    "key": {"encryptionKey": "00" * 16, "userKeyId": 0},
    "frameNumber": "frame",
}


class CredentialSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_records_cloud_and_manual_sources(self):
        flow = VanMoofConfigFlow()
        flow._address = "AA:BB:CC:DD:EE:FF"
        flow._bikes = [ACCOUNT_BIKE]
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = Mock()
        flow.async_create_entry = Mock()

        await flow.async_step_cloud_pick({"bike": "0"})
        data = flow.async_create_entry.call_args.kwargs["data"]
        self.assertEqual(data[CONF_KEY_SOURCE], KEY_SOURCE_CLOUD)
        self.assertEqual(data[CONF_USER_KEY_ID], 0)

        await flow.async_step_credentials({CONF_KEY: "key", CONF_USER_KEY_ID: 1})
        data = flow.async_create_entry.call_args.kwargs["data"]
        self.assertEqual(data[CONF_KEY_SOURCE], KEY_SOURCE_MANUAL)

    async def test_reauth_updates_source_and_rejects_missing_account_key(self):
        flow = VanMoofConfigFlow()
        flow._get_reauth_entry = Mock(return_value=Mock())
        flow.async_update_reload_and_abort = Mock()
        flow.async_abort = Mock()

        flow._update_key_from_bike(ACCOUNT_BIKE)
        updates = flow.async_update_reload_and_abort.call_args.kwargs["data_updates"]
        self.assertEqual(updates[CONF_KEY_SOURCE], KEY_SOURCE_CLOUD)

        await flow.async_step_reauth_manual({CONF_KEY: "key", CONF_USER_KEY_ID: 1})
        updates = flow.async_update_reload_and_abort.call_args.kwargs["data_updates"]
        self.assertEqual(updates[CONF_KEY_SOURCE], KEY_SOURCE_MANUAL)

        flow.async_update_reload_and_abort.reset_mock()
        flow._update_key_from_bike({"key": {"userKeyId": 0}})
        flow.async_abort.assert_called_once_with(reason="missing_credentials")
        flow.async_update_reload_and_abort.assert_not_called()

    async def test_missing_account_key_is_not_trusted_at_setup(self):
        flow = VanMoofConfigFlow()
        flow.async_show_form = Mock()
        flow.async_create_entry = Mock()
        for key in (
            {"userKeyId": 0},
            {"encryptionKey": "not-hex", "userKeyId": 0},
            {"encryptionKey": "00" * 16, "userKeyId": 256},
        ):
            with self.subTest(key=key):
                flow._bikes = [{"key": key}]
                await flow.async_step_cloud_pick({"bike": "0"})
                self.assertEqual(
                    flow.async_show_form.call_args.kwargs["errors"],
                    {"base": "missing_credentials"},
                )
        flow.async_create_entry.assert_not_called()

    async def test_cloud_reauth_marks_existing_entry_as_cloud_sourced(self):
        flow = VanMoofConfigFlow()
        flow.hass = Mock()
        entry = Mock(data={"frame_number": "frame"})
        flow._get_reauth_entry = Mock(return_value=entry)
        flow.async_update_reload_and_abort = Mock()

        with patch(
            "custom_components.vanmoof.config_flow.async_get_bikes",
            new_callable=AsyncMock,
            return_value=[ACCOUNT_BIKE],
        ):
            await flow.async_step_reauth_cloud(
                {"username": "user", "password": "password"}
            )

        args = flow.async_update_reload_and_abort.call_args
        self.assertIs(args.args[0], entry)
        self.assertEqual(args.kwargs["data_updates"][CONF_KEY_SOURCE], KEY_SOURCE_CLOUD)
