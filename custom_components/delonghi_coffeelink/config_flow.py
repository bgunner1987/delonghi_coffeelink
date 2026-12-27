"""Config flow for the DeLonghi Coffee Link integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .ayla_client import (
    AuthError,
    AylaDevice,
    CloudError,
    DelonghiAylaClient,
    InvalidCredentialsError,
)
from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_REGION,
    DEFAULT_REGION,
    DOMAIN,
    REGION_EU,
    REGION_US,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_FIELD = {
    probatio.Required(CONF_PASSWORD): TextSelector(
        TextSelectorConfig(
            type=TextSelectorType.PASSWORD, autocomplete="current-password"
        )
    )
}
_REGION_FIELD = {
    probatio.Required(CONF_REGION, default=DEFAULT_REGION): SelectSelector(
        SelectSelectorConfig(
            options=[REGION_EU, REGION_US],
            translation_key=CONF_REGION,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )
}

STEP_USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        **_PASSWORD_FIELD,
        **_REGION_FIELD,
    }
)
STEP_REAUTH_SCHEMA = probatio.Schema(_PASSWORD_FIELD)
STEP_RECONFIGURE_SCHEMA = probatio.Schema({**_PASSWORD_FIELD, **_REGION_FIELD})


class DelonghiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def _async_try_login(
        self, email: str, password: str, region: str
    ) -> tuple[list[AylaDevice], dict[str, str]]:
        """Log in and list the machines; the errors are empty when that worked."""
        client = DelonghiAylaClient(
            async_get_clientsession(self.hass), email, password, region
        )
        try:
            await client.async_authenticate()
            devices = await client.async_get_devices()
        except InvalidCredentialsError:
            return [], {"base": "invalid_auth"}
        except (AuthError, CloudError) as err:
            _LOGGER.debug("Login failed: %s", err)
            return [], {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error during auth")
            return [], {"base": "unknown"}
        return devices, {} if devices else {"base": "no_devices"}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the account and create the entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_EMAIL: user_input[CONF_EMAIL].strip()}
            # Use the user's email as unique_id to prevent duplicate entries
            await self.async_set_unique_id(data[CONF_EMAIL].lower())
            self._abort_if_unique_id_configured()
            devices, errors = await self._async_try_login(
                data[CONF_EMAIL], data[CONF_PASSWORD], data[CONF_REGION]
            )
            if not errors:
                return self.async_create_entry(
                    title=f"DeLonghi ({devices[0].name})", data=data
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The cloud refuses the stored login data."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password of the same account."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            _, errors = await self._async_try_login(
                entry.data[CONF_EMAIL],
                user_input[CONF_PASSWORD],
                entry.data.get(CONF_REGION, DEFAULT_REGION),
            )
            # Whether machines are listed is not a question of the password.
            if not errors or errors["base"] == "no_devices":
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change password or region; the account itself stays the same."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            _, errors = await self._async_try_login(
                entry.data[CONF_EMAIL],
                user_input[CONF_PASSWORD],
                user_input[CONF_REGION],
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_SCHEMA,
                {CONF_REGION: entry.data.get(CONF_REGION, DEFAULT_REGION)},
            ),
            errors=errors,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
        )
