"""Diagnostics of an account: enough to debug a model, nothing that identifies it.

Property values can hold the serial number, the PIN and names typed into the
machine, so only the values this integration understands leave the house; of all
others just the name and the kind of value.
"""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .account import DelonghiConfigEntry
from .catalog import catalog_summary
from .const import CONF_EMAIL, CONF_PASSWORD, COUNTER_SENSORS, INFO_SENSORS
from .coordinator import DelonghiCoordinator

TO_REDACT = {CONF_EMAIL, CONF_PASSWORD}

_READABLE_PROPERTIES = {
    name for row in (*COUNTER_SENSORS, *INFO_SENSORS) for name in row[0]
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DelonghiConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of one account."""
    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "machines": [_machine(coord) for coord in entry.runtime_data.coordinators],
    }


def _machine(coord: DelonghiCoordinator) -> dict[str, Any]:
    return {
        "oem_model": coord.device.oem_model,
        "model": coord.device.model,
        "sw_version": coord.device.sw_version,
        "connection_status": coord.device.connection_status,
        "connected_at": coord.device.connected_at,
        "profile": coord.profile.key,
        "last_update_success": coord.last_update_success,
        "command_property": coord.command_property,
        "response_property": coord.response_property,
        "connected_property": coord.connected_property,
        "monitor_property": coord.monitor_property,
        "monitor": coord.monitor,
        "monitor_age_seconds": coord.monitor_age,
        "monitor_is_stale": coord.monitor_is_stale,
        "learned_start_frames": sorted(coord.learned_start_frames),
        "learned_stop_frames": sorted(coord.learned_stop_frames),
        "learned_wake_frame": coord.learned_wake_frame is not None,
        "uses_device_cloud_app_id": coord.uses_device_cloud_app_id,
        "catalogue": catalog_summary(coord.catalog),
        "properties": {
            name: _property(name, prop) for name, prop in sorted(coord.data.items())
        },
    }


def _property(name: str, prop: dict[str, Any]) -> dict[str, Any]:
    value = prop.get("value")
    return {
        "value": value if name in _READABLE_PROPERTIES else _kind(value),
        "data_updated_at": prop.get("data_updated_at"),
    }


def _kind(value: Any) -> str:
    kind = type(value).__name__
    return f"{kind}, {len(value)} characters" if isinstance(value, str) else kind
