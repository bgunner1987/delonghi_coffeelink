"""Sensor platform for DeLonghi Coffee Link."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .account import DelonghiConfigEntry
from .ayla_client import mask_dsn, normalize_signed_app_id
from .const import (
    APP_ID_PROPERTY,
    CONNECTION_STATUS_OPTIONS,
    COUNTER_MEASUREMENTS,
    COUNTER_SENSORS,
    INFO_SENSORS,
    INTEGRATION_CLOUD_APP_ID,
    MACHINE_STATUS_OPTIONS,
    MEASUREMENT_WATER_LITERS,
    normalize_connection_status,
)
from .coordinator import DelonghiCoordinator
from .counters import counter_breakdown, parse_counter_value, parse_water_volume_liters
from .entity import DelonghiEntity

# Everything comes from the coordinator's poll.
PARALLEL_UPDATES = 0

_HA_CLOUD_SESSION_APP_ID = normalize_signed_app_id(INTEGRATION_CLOUD_APP_ID)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Measurement:
    """How a counter that carries a physical quantity is published.

    One entry per token of ``COUNTER_MEASUREMENTS``; the counter entity itself
    knows nothing about which key is a volume, so adding a measured counter is a
    const.py change only.
    """

    parse: Callable[[Any], int | float | None]
    device_class: SensorDeviceClass
    unit: str
    precision: int


_MEASUREMENTS: dict[str, _Measurement] = {
    MEASUREMENT_WATER_LITERS: _Measurement(
        parse=parse_water_volume_liters,
        device_class=SensorDeviceClass.WATER,
        unit=UnitOfVolume.LITERS,
        precision=3,
    ),
}


def _resolve_property(data: dict[str, Any] | None, candidates: list[str]) -> str | None:
    """Return the first candidate property name present on the device, else None.

    Property names differ across DeLonghi models (e.g. d700_tot_bev_b on Soul vs
    d701_tot_bev_b on Eletta Explore), so each sensor declares a candidate list.
    """
    data = data or {}
    for candidate in candidates:
        if candidate in data:
            return candidate
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DelonghiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of every machine, limited to what it publishes."""

    @callback
    def _add_machine(coord: DelonghiCoordinator) -> None:
        entities: list[SensorEntity] = []
        for candidates, key, _friendly, _icon in COUNTER_SENSORS:
            prop_name = _resolve_property(coord.data, candidates)
            if prop_name is None:
                _LOGGER.debug(
                    "Skipping counter '%s' for dsn=%s: none of %s present",
                    key,
                    mask_dsn(coord.device.dsn),
                    candidates,
                )
                continue
            entities.append(DelonghiCounterSensor(coord, prop_name, key))
        for candidates, key, _friendly, _icon in INFO_SENSORS:
            prop_name = _resolve_property(coord.data, candidates)
            if prop_name is None:
                _LOGGER.debug(
                    "Skipping info sensor '%s' for dsn=%s: none of %s present",
                    key,
                    mask_dsn(coord.device.dsn),
                    candidates,
                )
                continue
            entities.append(DelonghiInfoSensor(coord, prop_name, key))
        entities.append(DelonghiConnectionSensor(coord))
        entities.append(DelonghiLastConnectedSensor(coord))
        entities.append(DelonghiMachineStatusSensor(coord))
        entities.append(DelonghiMonitorPublishedSensor(coord))
        entities.append(DelonghiLastCommandSensor(coord))
        if coord.profile.uses_cloud_session and APP_ID_PROPERTY in (coord.data or {}):
            entities.append(DelonghiCloudSessionAppIdSensor(coord))
        async_add_entities(entities)

    entry.runtime_data.async_for_each_machine(_add_machine)


class DelonghiCounterSensor(DelonghiEntity, SensorEntity):
    """Lifetime counter, TOTAL_INCREASING.

    Publishes a plain count, or the scaled physical quantity declared for this
    key in ``COUNTER_MEASUREMENTS``. TOTAL_INCREASING is kept for measured
    counters too: they are lifetime meters, and a filter change resetting d555
    is exactly what that state class is meant to absorb.
    """

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self,
        coord: DelonghiCoordinator,
        prop_name: str,
        key: str,
    ) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, key)
        self._prop_name = prop_name
        self._logged_unparseable = False
        # A plain count unless const.py declares this counter as a measurement.
        self._parse: Callable[[Any], int | float | None] = parse_counter_value
        measurement = _MEASUREMENTS.get(COUNTER_MEASUREMENTS.get(key, ""))
        if measurement is not None:
            self._parse = measurement.parse
            self._attr_device_class = measurement.device_class
            self._attr_native_unit_of_measurement = measurement.unit
            self._attr_suggested_display_precision = measurement.precision

    @property
    @override
    def native_value(self) -> int | float | None:
        prop = (self.coordinator.data or {}).get(self._prop_name)
        if not prop:
            return None
        val = prop.get("value")
        if val is None:
            return None
        # Soul exposes counters as plain integers; newer models (Eletta) publish
        # some as a JSON object of per-recipe sub-counts. parse_counter_value
        # handles both; an unparseable scalar yields None and is logged once so
        # the format can be reported and the parser extended.
        result = self._parse(val)
        if result is None and not self._logged_unparseable:
            self._logged_unparseable = True
            _LOGGER.warning(
                "Counter '%s' (%s): value is not a plain integer "
                "(base_type=%s, raw=%r). Sensor left unknown - please report "
                "this raw value so the parser can be extended",
                self._prop_name,
                self.name,
                prop.get("base_type"),
                val,
            )
        return result

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        prop = (self.coordinator.data or {}).get(self._prop_name)
        if not prop:
            return None
        return counter_breakdown(prop.get("value"))


class DelonghiInfoSensor(DelonghiEntity, SensorEntity):
    """Generic info sensor (version string, timestamp, etc.).

    The concrete property name is resolved per-model at setup time (see
    INFO_SENSORS candidate lists), so no name fallback is needed here.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coord: DelonghiCoordinator,
        prop_name: str,
        key: str,
    ) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, key)
        self._prop_name = prop_name

    @property
    @override
    def native_value(self) -> StateType:
        prop = (self.coordinator.data or {}).get(self._prop_name)
        if not prop:
            return None
        value: StateType = prop.get("value")
        return value


class DelonghiConnectionSensor(DelonghiEntity, SensorEntity):
    """Exposes Ayla connection status (Online / Offline)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "connection_status")
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = list(CONNECTION_STATUS_OPTIONS)

    @property
    @override
    def native_value(self) -> str:
        return normalize_connection_status(self.coordinator.device.connection_status)


class DelonghiLastConnectedSensor(DelonghiEntity, SensorEntity):
    """When the machine last connected to the De'Longhi (Ayla) cloud.

    Read from the device record's ``connected_at``, NOT from the
    ``device_connected`` / ``app_device_connected`` datapoint this sensor used
    to expose. That datapoint is an application-level ping: it goes stale while
    the machine keeps talking to the cloud (two months out of date on the
    reference Soul), and on cloud-session models it is written by this
    integration itself - so it reported a comfortable timestamp for a machine
    that had been off the network for ten days. No fallback on purpose: an
    unknown state is worth more than a plausible wrong date.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "last_connected")
        self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    @override
    def native_value(self) -> datetime | None:
        parsed = dt_util.parse_datetime(self.coordinator.device.connected_at or "")
        # A TIMESTAMP sensor rejects a naive datetime with a ValueError on every
        # state write; the cloud normally sends "...Z" but nothing guarantees it.
        if parsed is None or parsed.tzinfo is None:
            return None
        return parsed


class DelonghiMonitorPublishedSensor(DelonghiEntity, SensorEntity):
    """When the machine last PUBLISHED its status, not when we last read it.

    Diagnostic, and the one number that separates "the machine is resting" from
    "the machine has gone quiet". Machine Status looks identical either way -
    that is the whole problem it exists to expose - so this carries Ayla's own
    ``data_updated_at`` for the monitor datapoint, which the integration already
    receives on every poll and used to discard.

    Pair it with an alert: a value drifting past MONITOR_MAX_AGE means the cloud
    link has wedged, and no amount of successful polling will say so.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "monitor_published")
        self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    @override
    def native_value(self) -> datetime | None:
        published = self.coordinator.monitor_updated_at
        # TIMESTAMP rejects a naive datetime on every state write.
        if published is None or published.tzinfo is None:
            return None
        return published


class DelonghiMachineStatusSensor(DelonghiEntity, SensorEntity):
    """Machine operational state (standby, ready, rinsing, ...).

    Decoded from the monitor blob the machine publishes. Which datapoint carries it depends on the
    model, so the coordinator resolves it per machine (issue #14). Contributed via
    PR #5 (@TischenkoArseny, based on the DlghIoT client). ``None``/unknown if the
    blob doesn't parse on this model - the parse error is surfaced as an attribute.
    """

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "machine_status")
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = list(MACHINE_STATUS_OPTIONS)

    @property
    @override
    def native_value(self) -> str | None:
        monitor = self.coordinator.monitor or {}
        if "error" in monitor:
            return "unknown"
        # A blob the machine stopped publishing days ago is not a status. Saying
        # `standby` here is what let a wedged cloud link look like a machine at
        # rest - every entity available, nothing to alert on, automations silent.
        if self.coordinator.monitor_is_stale:
            return None
        return monitor.get("status_name")

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        monitor = self.coordinator.monitor or {}
        attrs: dict[str, Any] = {}
        for key in ("status", "progress", "action", "accessory", "error"):
            if key in monitor:
                attrs[key] = monitor[key]
        published = self.coordinator.monitor_updated_at
        if published is not None:
            attrs["last_published"] = published.isoformat()
            attrs["stale"] = self.coordinator.monitor_is_stale
        # Surface the raw switches/alarms bitfields as hex for troubleshooting,
        # but only on ECAM models: the monitor parser may fill these keys for any
        # model, so this uses_cloud_session gate is what keeps them off the Soul.
        if self.coordinator.profile.uses_cloud_session:
            if "switches" in monitor:
                attrs["switches"] = f"0x{monitor['switches']:04X}"
            if "alarms" in monitor:
                attrs["alarms"] = f"0x{monitor['alarms']:08X}"
        return attrs


def _parse_cloud_session_app_id(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        return normalize_signed_app_id(int(str(raw).strip()))
    except TypeError, ValueError:
        return None


def _cloud_session_holder(app_id: int | None, own_app_id: int | None = None) -> str:
    """Who holds the machine's cloud session slot.

    ``own_app_id`` is the id THIS coordinator registers for the machine. On ECAM
    models that is the machine's own device signature (issue #15), which the
    official app uses too - so "ha" there means "a session with this machine's
    id is open", not "opened by Home Assistant". Falls back to the generic
    constant when the coordinator id is unavailable.
    """
    if app_id is None:
        return "unknown"
    if app_id == 0:
        return "free"
    if app_id == (_HA_CLOUD_SESSION_APP_ID if own_app_id is None else own_app_id):
        return "ha"
    return "foreign"


class DelonghiCloudSessionAppIdSensor(DelonghiEntity, SensorEntity):
    """Diagnostic: machine property ``app_id`` (current cloud session holder).

    Unlike ``Last Connected`` (``app_device_connected``), this is the slot the
    official Coffee Link app checks before connecting — not the last connect POST.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "cloud_session_app_id")

    @property
    @override
    def native_value(self) -> int | None:
        prop = (self.coordinator.data or {}).get(APP_ID_PROPERTY)
        if not isinstance(prop, dict):
            return None
        return _parse_cloud_session_app_id(prop.get("value"))

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        app_id = self.native_value
        attrs: dict[str, Any] = {
            "holder": _cloud_session_holder(app_id, self.coordinator.own_cloud_app_id),
            "session_id_source": (
                "device_signature"
                if self.coordinator.uses_device_cloud_app_id
                else "default_constant"
            ),
        }
        if app_id is not None:
            attrs["app_id_hex"] = f"{app_id & 0xFFFFFFFF:08x}"
        return attrs


class DelonghiLastCommandSensor(DelonghiEntity, SensorEntity):
    """Diagnostic: last command seen on the binary channel.

    Surfaces the command sniffer (see coordinator). When the official Coffee
    Link app sends a command, its exact base64 bytes appear here as the state,
    decoded in the attributes - including ``matches_integration`` which tells
    whether the app's bytes match what this integration would generate. This is
    the ground-truth needed to debug models where commands are silently ignored.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coord: DelonghiCoordinator) -> None:
        """Bind the entity to its machine."""
        super().__init__(coord, "last_captured_command")

    @property
    @override
    def native_value(self) -> str | None:
        rec = self.coordinator.last_captured_command
        if not rec:
            return None
        # Frames are short (<= ~24 base64 chars), well within the 255 limit.
        return rec.get("raw_b64")

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        rec = self.coordinator.last_captured_command or {}
        keys = (
            "origin",
            "type",
            "style",
            "beverage_name",
            "beverage_id",
            "action_name",
            "recipe",
            "params",
            "profile",
            "status",
            "crc",
            "crc_valid",
            "matches_integration",
            "builder_structural_b64",
            "structural_b64",
            "timestamp",
            "captured_at",
            "hex",
        )
        attrs = {k: rec[k] for k in keys if k in rec}
        resp = self.coordinator.last_machine_response
        if resp:
            attrs["last_machine_response_hex"] = resp.get("hex")
            attrs["last_machine_response_at"] = resp.get("captured_at")
        return attrs
