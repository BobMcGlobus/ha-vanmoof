"""Config flow for VanMoof.

Two ways to set a bike up:

* **VanMoof account** (recommended): log in, pick the bike, and the encryption
  key + user key id are fetched automatically. If the account lists the bike's
  MAC we use it directly; otherwise we ask which nearby device it is.
* **Manual**: pick the nearby device, then paste the key + user key id (e.g. from
  offline extraction when the cloud is unavailable).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
    async_scanner_by_source,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_FRAME_NUMBER,
    CONF_KEY,
    CONF_KEY_SOURCE,
    CONF_MODEL,
    CONF_PRIORITY,
    CONF_USER_KEY_ID,
    DEFAULT_PRIORITY,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    KEY_SOURCE_CLOUD,
    KEY_SOURCE_MANUAL,
    MAX_SCAN_INTERVAL_MINUTES,
    MIN_SCAN_INTERVAL_MINUTES,
    PRIORITIES,
    SX3_SERVICE_UUID,
)
from .vanmoof_cloud import (
    VanMoofAuthError,
    VanMoofCloudError,
    async_get_bikes,
    bike_label,
    extract_mac,
)

# S3s advertise as "ES3-<mac>", X3s as "EX3-<mac>".
_BIKE_NAME_PREFIXES = ("ES3-", "EX3-")


@callback
def is_vanmoof_bike(hass: HomeAssistant, info: BluetoothServiceInfoBleak) -> bool:
    """Tell whether an advertisement comes from a VanMoof S3/X3.

    The service UUID alone isn't enough. A Bluetooth proxy can report other
    devices' advertisements under its own address, and then the proxy itself
    looks like a bike (seen with an ESPHome proxy, which also showed up as an
    Oral-B toothbrush and a BTHome sensor at the same time).
    """
    if SX3_SERVICE_UUID not in info.service_uuids:
        return False
    if async_scanner_by_source(hass, info.address) is not None:
        # That's the address of a Bluetooth adapter or proxy, not a bike.
        return False
    name = info.name
    if not name or name.replace("-", ":").upper() == info.address.upper():
        # No name heard yet; the service UUID has to do.
        return True
    return name.upper().startswith(_BIKE_NAME_PREFIXES)


def _clean_credentials(key: Any, user_key_id: Any) -> tuple[str, int] | None:
    """Return the key (without stray whitespace) and key id, or None if unusable.

    The key has to be a hex AES key, and the key id is sent as a single byte.
    """
    if not isinstance(key, str) or type(user_key_id) is not int:
        return None
    key = "".join(key.split())
    try:
        key_bytes = bytes.fromhex(key)
    except ValueError:
        return None
    if len(key_bytes) not in (16, 24, 32) or not 0 <= user_key_id <= 255:
        return None
    return key, user_key_id


class VanMoofConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle setup of a VanMoof bike."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str | None = None
        self._key: str | None = None
        self._user_key_id: int | None = None
        self._key_source: str = KEY_SOURCE_MANUAL
        self._frame_number: str | None = None
        self._model: str | None = None
        self._bikes: list[dict[str, Any]] = []
        # The account's macAddress is NOT the BLE advertising address, so it's
        # only used as a soft default in the picker, never as the real address.
        self._mac_hint: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> VanMoofOptionsFlow:
        return VanMoofOptionsFlow()

    # --- entry points --------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose the account or the manual path."""
        return self.async_show_menu(step_id="user", menu_options=["cloud", "manual"])

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a bike found automatically via the manifest matcher."""
        if not is_vanmoof_bike(self.hass, discovery_info):
            return self.async_abort(reason="not_vanmoof")
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self._name = discovery_info.name
        self.context["title_placeholders"] = {
            "name": discovery_info.name or discovery_info.address
        }
        # Address is already known; still offer account vs. manual for the key.
        return self.async_show_menu(step_id="user", menu_options=["cloud", "manual"])

    # --- cloud path ----------------------------------------------------------

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in to the VanMoof account and fetch the bikes."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._bikes = await async_get_bikes(
                    self.hass,
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                )
            except VanMoofAuthError:
                errors["base"] = "invalid_auth"
            except VanMoofCloudError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_cloud_pick()

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="cloud", data_schema=schema, errors=errors)

    async def async_step_cloud_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick which account bike to add; key comes from the account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            bike = self._bikes[int(user_input["bike"])]
            credentials = self._account_credentials(bike)
            if credentials is None:
                errors["base"] = "missing_credentials"
            else:
                self._key, self._user_key_id = credentials
                self._key_source = KEY_SOURCE_CLOUD
                self._frame_number = bike.get("frameNumber")
                self._model = bike.get("modelName")
                self._name = self._name or bike.get("name") or bike.get("frameNumber")

                # From discovery the address is the real advertised one -> use it.
                if self._address:
                    await self.async_set_unique_id(
                        self._address, raise_on_progress=False
                    )
                    self._abort_if_unique_id_configured()
                    return self._create_entry()
                # The account MAC is only a hint, not the advertising address.
                self._mac_hint = extract_mac(bike)
                return await self.async_step_pick_device()

        options = {str(i): bike_label(bike) for i, bike in enumerate(self._bikes)}
        schema = vol.Schema({vol.Required("bike"): vol.In(options)})
        return self.async_show_form(
            step_id="cloud_pick", data_schema=schema, errors=errors
        )

    async def async_step_pick_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fallback: choose the BLE device for an already-known cloud bike."""
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create_entry()

        return self.async_show_form(
            step_id="pick_device", data_schema=self._ble_picker_schema()
        )

    # --- manual path ---------------------------------------------------------

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the nearby device (unless discovery already gave us one)."""
        if self._address is not None:
            # Came from discovery: address known, go straight to key entry.
            return await self.async_step_credentials()

        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return await self.async_step_credentials()

        return self.async_show_form(
            step_id="manual", data_schema=self._ble_picker_schema()
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the bike's encryption key and user key id manually."""
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials = _clean_credentials(
                user_input[CONF_KEY], user_input[CONF_USER_KEY_ID]
            )
            if credentials is None:
                errors["base"] = "invalid_key"
            else:
                self._key, self._user_key_id = credentials
                self._key_source = KEY_SOURCE_MANUAL
                return self._create_entry()

        schema = vol.Schema(
            {
                vol.Required(CONF_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Required(CONF_USER_KEY_ID): vol.Coerce(int),
            }
        )
        return self.async_show_form(
            step_id="credentials", data_schema=schema, errors=errors
        )

    # --- reauth --------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Triggered when reads keep failing after connecting (bad key)."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the same two paths as initial setup, not just manual entry."""
        return self.async_show_menu(
            step_id="reauth_confirm",
            menu_options=["reauth_cloud", "reauth_manual"],
        )

    async def async_step_reauth_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-fetch the key from the VanMoof account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._bikes = await async_get_bikes(
                    self.hass,
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                )
            except VanMoofAuthError:
                errors["base"] = "invalid_auth"
            except VanMoofCloudError:
                errors["base"] = "cannot_connect"
            else:
                # Match this entry's bike automatically where possible, so the
                # user doesn't have to pick it again.
                frame = self._get_reauth_entry().data.get(CONF_FRAME_NUMBER)
                bike = next(
                    (b for b in self._bikes if b.get("frameNumber") == frame), None
                )
                if bike is None and len(self._bikes) == 1:
                    bike = self._bikes[0]
                if bike is None:
                    return await self.async_step_reauth_pick()
                return self._update_key_from_bike(bike)

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(
            step_id="reauth_cloud", data_schema=schema, errors=errors
        )

    async def async_step_reauth_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Several account bikes and no frame-number match: ask which one."""
        if user_input is not None:
            return self._update_key_from_bike(self._bikes[int(user_input["bike"])])

        options = {str(i): bike_label(bike) for i, bike in enumerate(self._bikes)}
        return self.async_show_form(
            step_id="reauth_pick",
            data_schema=vol.Schema({vol.Required("bike"): vol.In(options)}),
        )

    async def async_step_reauth_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user supply a corrected encryption key + user key id."""
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials = _clean_credentials(
                user_input[CONF_KEY], user_input[CONF_USER_KEY_ID]
            )
            if credentials is None:
                errors["base"] = "invalid_key"
            else:
                key, user_key_id = credentials
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(),
                    data_updates={
                        CONF_KEY: key,
                        CONF_USER_KEY_ID: user_key_id,
                        CONF_KEY_SOURCE: KEY_SOURCE_MANUAL,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Required(CONF_USER_KEY_ID): vol.Coerce(int),
            }
        )
        return self.async_show_form(
            step_id="reauth_manual", data_schema=schema, errors=errors
        )

    def _update_key_from_bike(self, bike: dict[str, Any]) -> ConfigFlowResult:
        """Write the account's key for ``bike`` onto the reauthenticating entry."""
        credentials = self._account_credentials(bike)
        if credentials is None:
            return self.async_abort(reason="missing_credentials")
        key, user_key_id = credentials
        return self.async_update_reload_and_abort(
            self._get_reauth_entry(),
            data_updates={
                CONF_KEY: key,
                CONF_USER_KEY_ID: user_key_id,
                CONF_KEY_SOURCE: KEY_SOURCE_CLOUD,
                CONF_FRAME_NUMBER: bike.get("frameNumber"),
                CONF_MODEL: bike.get("modelName"),
            },
        )

    # --- helpers -------------------------------------------------------------

    @staticmethod
    def _account_credentials(bike: dict[str, Any]) -> tuple[str, int] | None:
        key = bike.get("key")
        if not isinstance(key, dict):
            return None
        return _clean_credentials(key.get("encryptionKey"), key.get("userKeyId"))

    def _ble_picker_schema(self) -> vol.Schema:
        """Build a device picker, VanMoof bikes first, with sensible fallback."""
        current = self._async_current_ids()
        bikes: dict[str, str] = {}
        others: dict[str, str] = {}
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in current:
                continue
            if is_vanmoof_bike(self.hass, info):
                bikes[info.address] = f"{info.name or 'VanMoof'} ({info.address})"
            else:
                others[info.address] = f"{info.name or 'Unknown'} ({info.address})"

        choices = bikes or others
        # Soft default: the account MAC, but only if it's actually advertising.
        # (It usually isn't the BLE address, so we never force it as a choice.)
        default = self._mac_hint if self._mac_hint in choices else None
        if choices:
            if default is not None:
                marker = vol.Required(CONF_ADDRESS, default=default)
            else:
                marker = vol.Required(CONF_ADDRESS)
            return vol.Schema({marker: vol.In(choices)})
        # Nothing advertising: the bike must be in range to be set up (the
        # account MAC won't connect). Offer a manual field as a last resort.
        return vol.Schema({vol.Required(CONF_ADDRESS): str})

    def _create_entry(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._name or self._address or "VanMoof",
            data={
                CONF_ADDRESS: self._address,
                CONF_KEY: self._key,
                CONF_USER_KEY_ID: self._user_key_id,
                CONF_KEY_SOURCE: self._key_source,
                CONF_FRAME_NUMBER: self._frame_number,
                CONF_MODEL: self._model,
            },
        )


class VanMoofOptionsFlow(OptionsFlow):
    """Options: adjust how often the bike is polled."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(
                        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
                    ),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(
                        min=MIN_SCAN_INTERVAL_MINUTES,
                        max=MAX_SCAN_INTERVAL_MINUTES,
                    ),
                ),
                vol.Required(
                    CONF_PRIORITY,
                    default=options.get(CONF_PRIORITY, DEFAULT_PRIORITY),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=PRIORITIES,
                        translation_key="priority",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
