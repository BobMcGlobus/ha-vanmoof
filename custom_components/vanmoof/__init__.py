"""The VanMoof integration."""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from .const import CONF_KEY, CONF_USER_KEY_ID, CONF_VERIFIED_KEY, PLATFORMS
from .coordinator import VanMoofConfigEntry, VanMoofCoordinator, key_fingerprint

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: VanMoofConfigEntry) -> bool:
    """Set up VanMoof from a config entry."""
    coordinator = VanMoofCoordinator(hass, entry)
    # Deliberately NOT async_config_entry_first_refresh(): a bike is often out of
    # range or asleep, and blocking setup on it would mean no entities at all —
    # including the passive presence sensor and the Refresh button, which are
    # exactly what you want when the bike isn't there. Refresh once (errors are
    # logged, not raised); entities load unavailable and recover on a later poll.
    await coordinator.async_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Apply a changed poll interval (options flow) by reloading the entry.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VanMoofConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: VanMoofConfigEntry) -> bool:
    """Migrate an old entry."""
    if entry.version > 1:
        # Downgrade from a future version.
        return False

    if entry.minor_version < 2:
        # 1.2 records which key has completed a poll. Older entries never
        # recorded it, and the in-memory record was lost on every restart (#3).
        # They have been running, and a wrong key would have asked for reauth
        # long ago, so take the stored key as proven instead of re-arming the
        # wrong-key heuristic against a bike that may just be asleep.
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_VERIFIED_KEY: key_fingerprint(
                    entry.data[CONF_KEY], entry.data[CONF_USER_KEY_ID]
                ),
            },
            minor_version=2,
        )
        _LOGGER.debug("migrated %s to version 1.2", entry.title)

    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: VanMoofConfigEntry
) -> None:
    """Reload the entry when its options change."""
    # The coordinator also updates the entry when a key proves itself; that
    # must not reload it.
    if entry.options == entry.runtime_data.options:
        return
    await hass.config_entries.async_reload(entry.entry_id)
