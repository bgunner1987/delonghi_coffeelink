"""Switch platform for DeLonghi Coffee Link: one on/off switch per machine.

Replaces the usual helper-plus-two-automations setup (an ``input_boolean``,
one automation sending Wake/Standby when it changes, another syncing it back
from Machine Status). The switch sends Wake or Standby itself and follows
Machine Status on its own; see ``power.py`` for how the two are reconciled.
"""

from collections.abc import Awaitable, Callable
import time
from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .account import DelonghiConfigEntry
from .coordinator import DelonghiCoordinator
from .entity import DelonghiEntity
from .power import PowerIntent, reported_power

# The coordinator puts commands in order itself, and a queued one has to be able
# to wait behind a cloud connect that takes minutes.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DelonghiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the power switch of every machine."""
    entry.runtime_data.async_for_each_machine(
        lambda coord: async_add_entities([DelonghiPowerSwitch(coord)])
    )


class DelonghiPowerSwitch(DelonghiEntity, SwitchEntity):
    """On = the machine is awake (or waking up); off = standby."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "power")
        self._intent = PowerIntent()

    @property
    @override
    def is_on(self) -> bool | None:
        return self._intent.resolve(
            reported_power(self.coordinator.monitor), time.monotonic()
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "machine_status": self.coordinator.monitor.get("status_name"),
            "requested": (
                None
                if self._intent.target is None
                else ("on" if self._intent.target else "off")
            ),
        }

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._command(True, self.coordinator.async_send_wake)

    @override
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
