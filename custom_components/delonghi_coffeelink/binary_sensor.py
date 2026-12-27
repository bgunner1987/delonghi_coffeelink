"""Binary sensor platform for DeLonghi Coffee Link (ECAM maintenance alarms).

Maintenance state is decoded from the ``switches``/``alarms`` bitfields of the
machine monitor MonitorV2 blob (see ``monitor.py``). The parser fills
those bitfields for any model with a long-enough payload, but these maintenance
entities are created ONLY for ECAM models (``uses_cloud_session`` is True, e.g.
Eletta Explore) - so the PrimaDonna Soul gets no binary sensors and is untouched.

Bit layout derived from the DlghIoT client (TischenkoArseny, PR #9 / issue #7).
"""

from typing import Any, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .account import DelonghiConfigEntry
from .coordinator import DelonghiCoordinator
from .entity import DelonghiEntity

# Everything comes from the coordinator's poll.
PARALLEL_UPDATES = 0

_DECALC_PERCENT_PROPERTY = "d512_percentage_to_deca"
_GROUNDS_COUNTER_PROPERTY = "d551_cnt_coffee_fondi"


def _prop_int(data: dict[str, Any] | None, prop_name: str) -> int:
    if not data:
        return 0
    prop = data.get(prop_name)
    if not isinstance(prop, dict):
        return 0
    val = prop.get("value")
    if val is None:
        return 0
    try:
        return int(str(val).strip())
    except TypeError, ValueError:
        return 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DelonghiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the maintenance alarms of every machine that reports them."""

    @callback
    def _add_machine(coord: DelonghiCoordinator) -> None:
        # Maintenance bitfields are ECAM-only; never create these on Soul.
        if not coord.profile.uses_cloud_session:
            return
        async_add_entities(
            [
                DelonghiWaterTankBinarySensor(coord),
                DelonghiWasteContainerBinarySensor(coord),
                DelonghiDecalcificationBinarySensor(coord),
                DelonghiFilterBinarySensor(coord),
            ]
        )

    entry.runtime_data.async_for_each_machine(_add_machine)


class _Base(DelonghiEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def _monitor(self) -> dict[str, Any]:
        return self.coordinator.monitor or {}

    @property
    @override
    def available(self) -> bool:
        monitor = self._monitor()
        return super().available and "alarms" in monitor and "error" not in monitor


class DelonghiWaterTankBinarySensor(_Base):
    """Water tank empty or removed (monitor alarm bit 0 / switch bit 4)."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "water_tank_empty")

    @property
    @override
    def is_on(self) -> bool | None:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return None
        switches = monitor.get("switches", 0)
        alarms = monitor["alarms"]
        # Switch bit 4 set = tank removed (same polarity as waste container bit 3).
        tank_missing = bool((switches >> 4) & 1)
        # Empty only: alarm bit 0 or tank missing - not bit 16 (low water warning).
        return bool((alarms >> 0) & 1 or tank_missing)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return {}
        switches = monitor.get("switches", 0)
        alarms = monitor["alarms"]
        return {
            "water_tank_present": not bool((switches >> 4) & 1),
            "water_level_high": bool((switches >> 7) & 1),
            "water_level_low": bool((switches >> 6) & 1),
            "water_empty_alarm": bool((alarms >> 0) & 1),
            "water_low_alarm": bool((alarms >> 16) & 1),
            "water_tank_alarm": bool((alarms >> 13) & 1),
        }


class DelonghiWasteContainerBinarySensor(_Base):
    """Waste container full or missing."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "waste_container_full")

    @property
    @override
    def is_on(self) -> bool | None:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return None
        alarms = monitor["alarms"]
        switches = monitor.get("switches", 0)
        waste_full = bool((alarms >> 1) & 1)
        container_present = not bool((switches >> 3) & 1)
        return (not container_present) or waste_full

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return {}
        switches = monitor.get("switches", 0)
        alarms = monitor["alarms"]
        return {
            "waste_container_present": not bool((switches >> 3) & 1),
            "waste_full_alarm": bool((alarms >> 1) & 1),
            "grounds_counter": _prop_int(
                self.coordinator.data, _GROUNDS_COUNTER_PROPERTY
            ),
        }


class DelonghiDecalcificationBinarySensor(_Base):
    """Decalcification needed (alarm bit or percentage threshold)."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "decalcification_needed")

    @property
    @override
    def is_on(self) -> bool | None:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return None
        descale_alarm = bool((monitor["alarms"] >> 2) & 1)
        decalc_percent = _prop_int(self.coordinator.data, _DECALC_PERCENT_PROPERTY)
        return descale_alarm or decalc_percent >= 90

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return {}
        return {
            "descale_alarm": bool((monitor["alarms"] >> 2) & 1),
            "decalc_percentage": _prop_int(
                self.coordinator.data, _DECALC_PERCENT_PROPERTY
            ),
        }


class DelonghiFilterBinarySensor(_Base):
    """Water filter replacement needed."""

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "filter_change_needed")

    @property
    @override
    def is_on(self) -> bool | None:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return None
        return bool((monitor["alarms"] >> 3) & 1)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        monitor = self._monitor()
        if "alarms" not in monitor:
            return {}
        return {
            "filter_alarm": bool((monitor["alarms"] >> 3) & 1),
        }
