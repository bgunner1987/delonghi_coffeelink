"""DeLonghi Coffee Link integration (PrimaDonna Soul et autres modeles Ayla-based)."""

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .account import DelonghiAccount, DelonghiConfigEntry, machine_dsns
from .ayla_client import (
    AuthError,
    CloudError,
    DelonghiAylaClient,
    InvalidCredentialsError,
    mask_dsn,
)
from .const import CONF_EMAIL, CONF_PASSWORD, CONF_REGION, DEFAULT_REGION, DOMAIN
from .coordinator import DelonghiCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once, independent of any account being loaded."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DelonghiConfigEntry) -> None:
    """Log in, list the machines of the account and set up each of them."""
    client = DelonghiAylaClient(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_REGION, DEFAULT_REGION),
    )

    try:
        await client.async_authenticate()
        devices = await client.async_get_devices()
    except InvalidCredentialsError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_credentials"
        ) from err
    except (AuthError, CloudError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cloud_unreachable",
            translation_placeholders={"error": str(err)},
        ) from err

    if not devices:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="no_devices"
        )

    account = DelonghiAccount(hass, entry, client)
    for device in devices:
        _LOGGER.debug(
            "Discovered DeLonghi device: dsn=%s oem_model=%s model=%s sw_version=%s "
            "connection_status=%s lan_ip=%s",
            mask_dsn(device.dsn),
            device.oem_model,
            device.model,
            device.sw_version,
            device.connection_status,
            device.lan_ip,
        )
        # One coordinator per device
        coord = DelonghiCoordinator(hass, entry, client, device)
        # Restore any Eletta frames learned in previous runs before the first
        # refresh, so buttons can replay immediately after a restart.
        await coord.async_load_learned()
        await coord.async_config_entry_first_refresh()
        _LOGGER.debug(
            "Ayla properties for dsn=%s (%d total): %s",
            mask_dsn(device.dsn),
            len(coord.data),
            ", ".join(sorted(coord.data)),
        )
        coord.on_machines_listed = account.async_machines_listed
        account.coordinators.append(coord)

    entry.runtime_data = account
    account.async_machines_listed(devices)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: DelonghiConfigEntry) -> None:
    """Unload the platforms; the coordinators shut themselves down with the entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: DelonghiConfigEntry, device: dr.AnyDeviceEntry
) -> bool:
    """Allow deleting a machine by hand once the account no longer lists it."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    account = entry.runtime_data
    dsns = machine_dsns(device)
    if any(account.async_is_listed(dsn) for dsn in dsns):
        return False
    await account.async_forget(dsns)
    return True
