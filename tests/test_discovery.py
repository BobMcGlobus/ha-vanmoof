"""Tests for telling a bike's advertisement apart from anything else."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from custom_components.vanmoof import config_flow
from custom_components.vanmoof.config_flow import VanMoofConfigFlow, is_vanmoof_bike
from custom_components.vanmoof.const import SX3_SERVICE_UUID

BIKE = "F8:94:5E:C9:B1:1A"
PROXY = "28:56:2F:92:34:AA"


def adv(address=BIKE, name="ES3-F88A5EC9B11A", uuids=(SX3_SERVICE_UUID,)):
    return SimpleNamespace(address=address, name=name, service_uuids=list(uuids))


def scanners(*addresses):
    """Patch the scanner lookup so these addresses belong to adapters/proxies."""
    return patch.object(
        config_flow,
        "async_scanner_by_source",
        side_effect=lambda hass, source: object() if source in addresses else None,
    )


class IsVanMoofBikeTests(unittest.TestCase):
    def test_s3_and_x3_names_are_bikes(self):
        with scanners(PROXY):
            self.assertTrue(is_vanmoof_bike(Mock(), adv(name="ES3-F88A5EC9B11A")))
            self.assertTrue(is_vanmoof_bike(Mock(), adv(name="EX3-F88A5EC9B11A")))

    def test_bike_without_a_name_yet_is_accepted(self):
        with scanners(PROXY):
            self.assertTrue(is_vanmoof_bike(Mock(), adv(name=None)))
            self.assertTrue(is_vanmoof_bike(Mock(), adv(name=BIKE)))
            self.assertTrue(is_vanmoof_bike(Mock(), adv(name=BIKE.replace(":", "-"))))

    def test_proxy_reporting_a_bike_under_its_own_address_is_not_a_bike(self):
        with scanners(PROXY):
            self.assertFalse(is_vanmoof_bike(Mock(), adv(address=PROXY, name=None)))
            self.assertFalse(
                is_vanmoof_bike(Mock(), adv(address=PROXY, name="everything-pr-9234a8"))
            )

    def test_other_names_and_missing_service_are_not_bikes(self):
        with scanners():
            self.assertFalse(is_vanmoof_bike(Mock(), adv(name="IO Series 34AA")))
            self.assertFalse(is_vanmoof_bike(Mock(), adv(uuids=())))


class BluetoothDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_of_a_proxy_is_aborted(self):
        flow = VanMoofConfigFlow()
        flow.hass = Mock()
        flow.async_abort = Mock(return_value="aborted")
        flow.async_set_unique_id = Mock()

        with scanners(PROXY):
            result = await flow.async_step_bluetooth(
                adv(address=PROXY, name="everything-pr-9234a8")
            )

        self.assertEqual(result, "aborted")
        flow.async_abort.assert_called_once_with(reason="not_vanmoof")
        flow.async_set_unique_id.assert_not_called()
