"""Button platform for DeLonghi Coffee Link - one button per beverage."""

import logging
from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .account import DelonghiConfigEntry
from .const import ACTION_START, ACTION_STOP, BEVERAGES
from .coordinator import DelonghiCoordinator
from .entity import DelonghiEntity

_LOGGER = logging.getLogger(__name__)

# The coordinator puts commands in order itself, and a queued one has to be able
# to wait behind a cloud connect that takes minutes.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DelonghiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the buttons of every machine."""

    @callback
    def _add_machine(coord: DelonghiCoordinator) -> None:
        entities: list[ButtonEntity] = [
            DelonghiWakeButton(coord),
            DelonghiStandbyButton(coord),
            *(
                DelonghiStartBeverageButton(coord, bev_id, key)
                for bev_id, key, _friendly, _icon in BEVERAGES
            ),
            DelonghiStopButton(coord),
            DelonghiDumpRecipesButton(coord),
            # One button per profile the machine's display offers; a machine that
            # offers none simply gets none.
            *(
                DelonghiSetProfileButton(coord, slot, label)
                for slot, label in coord.user_profile_labels().items()
            ),
        ]
        async_add_entities(entities)

    entry.runtime_data.async_for_each_machine(_add_machine)


class DelonghiButton(DelonghiEntity, ButtonEntity):
    """Base of every button: available even while the polls fail."""

    @property
    @override
    def available(self) -> bool:
        """Stay pressable during an outage - on purpose.

        Home Assistant skips a press on an unavailable entity without an error,
        so an automation would believe it had switched the machine off. Pressed
        during an outage the command is tried and its failure reported; an
        offline machine is refused by the coordinator. The way through
        unavailable would also be a state change, which the logbook shows as
        "Pressed" and which fires the state triggers watching the button.
        """
        return True


class DelonghiStartBeverageButton(DelonghiButton):
    """Press to START a specific beverage."""

    def __init__(self, coord: DelonghiCoordinator, bev_id: int, key: str) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, f"start_{key}")
        self._bev_id = bev_id

    @override
    async def async_press(self) -> None:
        _LOGGER.info("Start beverage 0x%02x (%s)", self._bev_id, self.name)
        await self.coordinator.async_send_beverage(self._bev_id, ACTION_START)


class DelonghiWakeButton(DelonghiButton):
    """Wake the machine from standby (captured cmd family 0x84 0x0f)."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "wake")

    @override
    async def async_press(self) -> None:
        _LOGGER.info("Sending WAKE to machine")
        await self.coordinator.async_send_wake()


class DelonghiStandbyButton(DelonghiButton):
    """Put the machine in standby / power it off (cmd family 0x84 0x0f, params 01 01).

    Same effect as pressing the physical power button. Validated live on the
    PrimaDonna Soul; on Eletta-style models the learned device signature is
    appended (see coordinator.async_send_standby).
    """

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "standby")

    @override
    async def async_press(self) -> None:
        _LOGGER.info("Sending STANDBY to machine")
        await self.coordinator.async_send_standby()


class DelonghiStopButton(DelonghiButton):
    """Press to STOP currently-running beverage (uses hot_water id + stop action as generic)."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "stop")

    @override
    async def async_press(self) -> None:
        # NOTE: the exact beverage_id used to stop may matter; using 0x10 (hot water)
        # since that's the captured example. If machine needs the running beverage id,
        # a future version can track current bev and stop it appropriately.
        _LOGGER.info("Generic stop command")
        await self.coordinator.async_send_beverage(0x10, ACTION_STOP)


class DelonghiDumpRecipesButton(DelonghiButton):
    """Diagnostic: log the machine's stored recipe datapoints (read-only).

    Sends nothing to the machine - only dumps the recipe definitions it already
    reports, so the recipe->command mapping can be confirmed (zero-touch work).
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "dump_recipes")

    @override
    async def async_press(self) -> None:
        self.coordinator.log_recipe_datapoints()


class DelonghiSetProfileButton(DelonghiButton):
    """Switch the machine to one user profile (a9 f0), one button per profile.

    A button and deliberately not a select: a profile changed on the machine's
    own panel produces no cloud traffic at all, so nothing here may claim to
    know which profile is active - a select would show a value that can be
    silently wrong for hours. A button claims nothing and is always pressable.
    """

    def __init__(self, coord: DelonghiCoordinator, slot: int, label: str) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, f"set_profile_{slot}")
        self._slot = slot
        self._attr_translation_key = "set_profile"
        self._attr_translation_placeholders = {"profile": label}
        self._attr_entity_category = EntityCategory.CONFIG

    @override
    async def async_press(self) -> None:
        _LOGGER.info("Switching to user profile %d (%s)", self._slot, self.name)
        await self.coordinator.async_send_profile(self._slot)
