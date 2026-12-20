"""DataUpdateCoordinator for VanMoof.

Owns the BLE lifecycle. Each cycle opens a short-lived, authenticated session
to the bike, reads state, and disconnects. Home Assistant's Bluetooth stack
transparently routes the connection through the local adapter or whichever
ESPHome proxy can currently reach the bike.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import logging
from typing import TypeVar

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FRAME_NUMBER,
    CONF_KEY,
    CONF_KEY_SOURCE,
    CONF_MODEL,
    CONF_PRIORITY,
    CONF_USER_KEY_ID,
    CONF_VERIFIED_KEY,
    DEFAULT_PRIORITY,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    KEY_SOURCE_CLOUD,
    PRESENCE_GRACE_SECONDS,
)
from .pymoof_vendor.clients.sx3 import BellTone, LockState, Sound, SX3Client

# Escalate to a reauth flow only after this many consecutive failures that
# happen *after* a successful connection, and only for a key that has never
# worked. Set high so a flaky connection at setup (incomplete GATT discovery,
# proxy contention) doesn't get mistaken for a bad key; a genuinely wrong key
# keeps failing and still surfaces eventually.
_AUTH_FAILURE_THRESHOLD = 5

# Back off polling after this many consecutive failed cycles, doubling the
# interval up to the cap. Keeps a wedged bike from being hammered every few
# minutes (which tends to keep it wedged) without giving up on it.
_FAILURES_BEFORE_BACKOFF = 3
_MAX_BACKOFF_INTERVAL = timedelta(minutes=60)

# While an unlock is in progress the bike reports neither locked nor unlocked.
# Look again soon instead of showing that until the next regular poll, but give
# up after a few tries so a bike stuck there isn't polled (and kept awake).
_UNLOCK_RECHECK_SECONDS = 15
_MAX_UNLOCK_RECHECKS = 4

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

type VanMoofConfigEntry = ConfigEntry[VanMoofCoordinator]


def key_fingerprint(key: str, user_key_id: int) -> str:
    """Short, one-way tag of a key, to tell whether *this* key has worked."""
    return hashlib.sha256(f"{key}:{user_key_id}".encode()).hexdigest()[:16]


class _StaleGattError(UpdateFailed):
    """Post-connect failure after which the GATT cache was dropped.

    Signals that retrying immediately is worthwhile, because the next connect
    rediscovers the services instead of reusing a stale table.
    """


@dataclass
class VanMoofData:
    """Snapshot of bike state from one poll.

    Core fields always come from a successful poll. The rest are best-effort:
    some characteristics (e.g. FRAME_NUMBER on certain firmware) return
    "Invalid Handle", so a failing optional read must not fail the whole poll.
    """

    battery: int
    distance_km: float
    speed_kmh: int
    lock_state: LockState
    frame_number: str | None = None
    module_battery: int | None = None
    bike_firmware: str | None = None
    has_error: bool = False
    charging: bool | None = None
    gear: int | None = None
    assist_level: int | None = None
    light_mode: int | None = None
    bell_tone: int | None = None


class VanMoofCoordinator(DataUpdateCoordinator[VanMoofData]):
    """Connects to the bike over BLE, authenticates, and polls state."""

    def __init__(self, hass: HomeAssistant, entry: VanMoofConfigEntry) -> None:
        minutes = entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=minutes),
        )
        self.entry = entry
        self.address: str = entry.data[CONF_ADDRESS]
        self._key: str = entry.data[CONF_KEY]
        self._user_key_id: int = entry.data[CONF_USER_KEY_ID]
        self._fingerprint = key_fingerprint(self._key, self._user_key_id)
        # A trusted key never triggers reauth: one from the account, or one that
        # has completed a poll before. VanMoof keys are static, so once proven,
        # every later post-connect failure is transient (a sleeping bike, a
        # wedged module), never a bad key. The proof lives in the entry, so a
        # restart or the reload after a reauth doesn't throw it away (#3).
        self._key_trusted = (
            entry.data.get(CONF_KEY_SOURCE) == KEY_SOURCE_CLOUD
            or entry.data.get(CONF_VERIFIED_KEY) == self._fingerprint
        )
        # From the cloud account at setup; the BLE read is unreliable.
        self.frame_number: str | None = entry.data.get(CONF_FRAME_NUMBER)
        self.model: str | None = entry.data.get(CONF_MODEL)
        self._post_connect_failures = 0
        self._failures = 0
        # Options this coordinator was built with; the update listener only
        # reloads when they change, not when we record a verified key.
        self.options = dict(entry.options)
        # When the last poll succeeded; sensors use it to keep showing a stale
        # value for a bounded window (e.g. battery/gear for 2h) before going
        # unavailable.
        self.last_success_time: datetime | None = None
        # The bike accepts only one BLE connection at a time, and both the poll
        # and one-off writes (lock, bell, selects, Refresh) open a session. This
        # lock serialises them so we never open two connections at once (which
        # the bike rejects with GATT "Unlikely error" / 133).
        self._lock = asyncio.Lock()
        # True while a BLE session is open. The bike stops advertising while it
        # is connected, so the presence sensor must not read that as "gone".
        self.connection_active = False
        self._unlock_rechecks = 0
        self._cancel_unlock_recheck: CALLBACK_TYPE | None = None
        entry.async_on_unload(self._async_cancel_unlock_recheck)

    async def _async_update_data(self) -> VanMoofData:
        try:
            data = await self._with_client(self._read_all)
        except Exception:
            self._failures += 1
            # Hammering a wedged module every few minutes tends to keep it wedged
            # (and floods the log). After a few failures, poll progressively less
            # often — the Refresh button still forces an immediate attempt.
            if self._failures >= _FAILURES_BEFORE_BACKOFF:
                self._back_off()
            raise
        self._failures = 0
        if self.entry.data.get(CONF_VERIFIED_KEY) != self._fingerprint:
            self._key_trusted = True
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={**self.entry.data, CONF_VERIFIED_KEY: self._fingerprint},
            )
        self.last_success_time = dt_util.utcnow()
        self._restore_interval()
        self._async_schedule_unlock_recheck(data.lock_state)
        return data

    @callback
    def _async_schedule_unlock_recheck(self, lock_state: LockState) -> None:
        """Poll again shortly if the bike is still busy unlocking."""
        self._async_cancel_unlock_recheck()
        if lock_state is not LockState.AWAITING_UNLOCK:
            self._unlock_rechecks = 0
            return
        if self._unlock_rechecks >= _MAX_UNLOCK_RECHECKS:
            return
        self._unlock_rechecks += 1

        async def _recheck(_now: datetime) -> None:
            self._cancel_unlock_recheck = None
            await self.async_request_refresh()

        self._cancel_unlock_recheck = async_call_later(
            self.hass, _UNLOCK_RECHECK_SECONDS, _recheck
        )

    @callback
    def _async_cancel_unlock_recheck(self) -> None:
        if self._cancel_unlock_recheck is not None:
            self._cancel_unlock_recheck()
            self._cancel_unlock_recheck = None

    @property
    def presence_grace_seconds(self) -> int:
        """How long the bike may go quiet before presence turns off."""
        priority = self.entry.options.get(CONF_PRIORITY, DEFAULT_PRIORITY)
        return PRESENCE_GRACE_SECONDS.get(
            priority, PRESENCE_GRACE_SECONDS[DEFAULT_PRIORITY]
        )

    def _configured_interval(self) -> timedelta:
        return timedelta(
            minutes=self.entry.options.get(
                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
            )
        )

    def _back_off(self) -> None:
        current = self.update_interval or self._configured_interval()
        backed_off = min(current * 2, _MAX_BACKOFF_INTERVAL)
        if backed_off > current:
            _LOGGER.debug("polling backed off to %s after failures", backed_off)
            self.update_interval = backed_off

    def _restore_interval(self) -> None:
        configured = self._configured_interval()
        if self.update_interval != configured:
            _LOGGER.debug("polling restored to %s", configured)
            self.update_interval = configured

    async def _with_client(
        self, action: Callable[[SX3Client], Awaitable[_T]]
    ) -> _T:
        """Serialise BLE sessions so only one connection is ever open."""
        async with self._lock:
            try:
                return await self._locked_with_client(action)
            except _StaleGattError as err:
                # The GATT cache was just dropped, so try again right away with a
                # fresh discovery instead of staying broken until the next poll.
                _LOGGER.debug("retrying with a fresh GATT discovery after: %s", err)
                return await self._locked_with_client(action)

    async def _locked_with_client(
        self, action: Callable[[SX3Client], Awaitable[_T]]
    ) -> _T:
        """Open a session, authenticate, run ``action``, always disconnect."""
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            # Not seen advertising right now (out of range / deep sleep).
            # Raising UpdateFailed marks entities unavailable and retries next
            # interval; at setup it becomes ConfigEntryNotReady.
            raise UpdateFailed(
                f"VanMoof {self.address} is not advertising / out of range"
            )

        try:
            client = await establish_connection(
                BleakClientWithServiceCache, ble_device, self.address
            )
        except BleakError as err:
            # Couldn't even connect: transient (out of range / busy). Retry next
            # cycle; don't count it against authentication.
            raise UpdateFailed(f"couldn't connect to the bike: {err}") from err

        self.connection_active = True
        try:
            sx3 = SX3Client(client, self._key, self._user_key_id)
            try:
                # authenticate() reads the CHALLENGE characteristic for a nonce
                # before the key is ever used to decrypt anything, so a failure
                # here is a transport problem (stale GATT table, flaky proxy,
                # module wedged), NEVER a wrong key. Don't count it as auth.
                await sx3.authenticate()
            except BleakError as err:
                await self._clear_cache(client)
                raise _StaleGattError(f"BLE error during handshake: {err}") from err

            try:
                result = await action(sx3)
            except BleakError as err:
                # Past the handshake: a bad key surfaces here (pymoof's
                # authenticate() returns silently), but so does a one-off glitch.
                await self._clear_cache(client)
                self._post_connect_failures += 1
                if (
                    not self._key_trusted
                    and self._post_connect_failures >= _AUTH_FAILURE_THRESHOLD
                ):
                    raise ConfigEntryAuthFailed(
                        f"authentication failed (check the encryption key): {err}"
                    ) from err
                raise _StaleGattError(f"BLE error after connecting: {err}") from err

            self._post_connect_failures = 0
            return result
        finally:
            try:
                await client.disconnect()
            except (BleakError, TimeoutError) as err:
                # Typically the bike rode off mid-session. What was read is
                # still good, so don't fail the poll over it.
                _LOGGER.debug("disconnect failed: %s", err)
            finally:
                # Always clear this, or the presence sensor keeps ignoring that
                # the bike is gone.
                self.connection_active = False

    async def _clear_cache(self, client: BleakClientWithServiceCache) -> None:
        """Drop the cached GATT table so the next connect rediscovers services.

        A stale cache (e.g. after the bike's module reboots) makes every read
        fail with "Unlikely error" (ATT 0x0E) that plain retries can't fix,
        because Home Assistant caches the services on disk.
        """
        try:
            cleared = await client.clear_cache()
            _LOGGER.debug("cleared GATT cache after error (ok=%s)", cleared)
        except Exception as cache_err:  # noqa: BLE001 - best effort
            _LOGGER.debug("could not clear the GATT cache: %s", cache_err)

    async def _read_all(self, sx3: SX3Client) -> VanMoofData:
        # Core reads define success; if these fail it's a real error (surfaced
        # by _with_client as UpdateFailed / reauth).
        distance_km = await sx3.get_distance_travelled()
        speed_kmh = await sx3.get_speed()
        lock_state = await sx3.get_lock_state()
        # Optional reads: best-effort, never fail the poll (some characteristics
        # return "Invalid Handle" on certain firmware).
        module_battery = await self._try_read(sx3.get_module_battery_level)
        bike_firmware = await self._try_read(sx3.get_bike_firmware_version)
        errors = await self._try_read(sx3.get_errors)
        charging = await self._try_read(sx3.get_motor_battery_state)
        gear = await self._try_read(sx3.get_gear)
        assist_level = await self._try_read(sx3.get_assist_level)
        light_mode = await self._try_read(sx3.get_light_mode_value)
        bell_tone = await self._try_read(sx3.get_bell_tone)
        # Battery last, with a re-read guard: the S3 reports a placeholder 100 %
        # for the first moment after waking, before the BMS reports the real SoC.
        # Reading it after the round-trips above, then re-reading if it's 100,
        # avoids a spurious 100 % on (re)connect. get_battery_level() reads the
        # motor/main battery.
        battery = await sx3.get_battery_level()
        if battery >= 100:
            await asyncio.sleep(2)
            battery = await sx3.get_battery_level()
        # Raw values, so a mapping can be checked against the bike from the log.
        _LOGGER.debug(
            "read: lock=%s assist=%s light=%s bell_tone=%s gear=%s battery=%s",
            lock_state, assist_level, light_mode, bell_tone, gear, battery,
        )
        return VanMoofData(
            battery=battery,
            distance_km=distance_km,
            speed_kmh=speed_kmh,
            lock_state=lock_state,
            frame_number=self.frame_number,
            module_battery=module_battery,
            bike_firmware=bike_firmware,
            has_error=bool(errors and any(errors)),
            charging=bool(charging) if charging is not None else None,
            gear=gear,
            assist_level=assist_level,
            light_mode=light_mode,
            bell_tone=bell_tone,
        )

    async def _try_read(
        self, read: Callable[[], Awaitable[_T]]
    ) -> _T | None:
        """Run an optional read; swallow failures so one bad characteristic
        doesn't fail the whole poll."""
        try:
            return await read()
        except Exception as err:  # noqa: BLE001 - optional, best-effort
            _LOGGER.debug("optional read %s failed: %s", read.__name__, err)
            return None

    async def async_set_lock(self, *, locked: bool) -> None:
        """Set lock state, then refresh so the lock entity reflects reality."""
        # As commands, 1 locks and 2 unlocks. Writing 0 (UNLOCKED) only wakes
        # the bike and leaves it locked. Same as VanMoofKit and the bike's
        # firmware (Knight1/vanmoof-s3-decomp, mainware/docs/ble-commands.md).
        target = LockState.LOCKED if locked else LockState.AWAITING_UNLOCK
        await self._with_client(lambda sx3: sx3.set_lock_state(target))
        await self.async_request_refresh()

    async def async_ring_bell(self) -> None:
        """Ring the bell / horn once (opens a short-lived session to do it)."""
        await self._with_client(lambda sx3: sx3.play_sound(Sound.HORN_1))

    async def async_set_assist(self, level: int) -> None:
        await self._with_client(lambda sx3: sx3.set_power_level(level))
        await self.async_request_refresh()

    async def async_set_light_mode(self, mode: int) -> None:
        await self._with_client(lambda sx3: sx3.set_light_mode(mode))
        await self.async_request_refresh()

    async def async_set_bell_tone(self, tone: BellTone) -> None:
        await self._with_client(lambda sx3: sx3.set_bell_tone(tone))
        await self.async_request_refresh()
