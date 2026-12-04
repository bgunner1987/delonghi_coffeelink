"""Switch platform for DeLonghi Coffee Link: one on/off switch per machine.

Replaces the usual helper-plus-two-automations setup (an ``input_boolean``,
one automation sending Wake/Standby when it changes, another syncing it back
from Machine Status). The switch sends Wake or Standby itself and follows
Machine Status on its own; see ``power.py`` for how the two are reconciled.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import DelonghiCoordinator
from .power import PowerIntent, reported_power

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinators: list[DelonghiCoordinator] = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(DelonghiPowerSwitch(coord) for coord in coordinators)


class DelonghiPowerSwitch(CoordinatorEntity[DelonghiCoordinator], SwitchEntity):
    """On = the machine is awake (or waking up); off = standby."""

    _attr_has_entity_name = True
    _attr_translation_key = "power"
    _attr_icon = "mdi:coffee-maker"

    def __init__(self, coord: DelonghiCoordinator) -> None:
        super().__init__(coord)
        self._attr_unique_id = f"{coord.device.dsn}_power"
        self._intent = PowerIntent()

    @property
    def device_info(self) -> DeviceInfo:
        d = self.coordinator.device
        return DeviceInfo(
            identifiers={(DOMAIN, d.dsn)},
            name=d.name or f"DeLonghi {d.dsn}",
            manufacturer=MANUFACTURER,
            model=d.oem_model or d.model,
            sw_version=d.sw_version,
            configuration_url=f"http://{d.lan_ip}" if d.lan_ip else None,
        )

    @property
    def is_on(self) -> bool | None:
        return self._intent.resolve(
            reported_power(self.coordinator.monitor), time.monotonic()
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "machine_status": self.coordinator.monitor.get("status_name"),
            "requested": (
                None
                if self._intent.target is None
                else ("on" if self._intent.target else "off")
            ),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._command(True, self.coordinator.async_send_wake)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._command(False, self.coordinator.async_send_standby)

    async def _command(self, target: bool, send: Callable[[], Awaitable[None]]) -> None:
        # Sent even if Machine Status already agrees: on the Eletta that status
        # can be minutes old, and a request skipped on the strength of a stale
        # status is exactly the failure this switch replaces. Wake and Standby
        # are distinct frames that set a state (02 01 / 01 01), not a toggle.
        token = self._intent.start(target)
        self.async_write_ha_state()
        try:
            await send()
        except BaseException:
            self._intent.failed(token)
            self.async_write_ha_state()
            raise
        self._intent.sent(token, time.monotonic())
        self.async_write_ha_state()
