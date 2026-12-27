"""The actions (services) of the integration and which machines they reach."""

import base64

import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    ACTION_START,
    ACTION_STOP,
    BEVERAGES,
    DOMAIN,
    SERVICE_SEND_RAW_COMMAND,
    SERVICE_START_BEVERAGE,
    SERVICE_STOP_BEVERAGE,
)
from .coordinator import DelonghiCoordinator, async_send_to_each

BEVERAGE_KEYS = [b[1] for b in BEVERAGES]

# The target is OPTIONAL on purpose, and it is NOT a free pass. With one machine
# set up it is used, so single-machine automations - almost all of them - keep
# working untouched. With several machines and no target, the call is refused by
# name (see _resolve_targets); that IS a behaviour change for multi-machine
# accounts, and a deliberate one: the previous answer to the ambiguity was to
# brew on every machine, which is the one outcome nobody can undo.
#
# Every target key Home Assistant can put in `data` is declared here, even the
# ones only expanded further down. These are plain services, not entity
# services, so HA passes the whole target block through into `call.data` and
# validates it against this schema - and probatio.Schema defaults to PREVENT_EXTRA.
# Declaring `target:` in services.yaml while accepting only device_id would make
# HA reject `area_id`/`entity_id` with "extra keys not allowed" before any
# handler ran, on a target its own UI offered.
_TARGET_KEYS = (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_AREA_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
)
_TARGET_SCHEMA = {
    probatio.Optional(key): probatio.All(probatio.EnsureList(), [cv.string])
    for key in _TARGET_KEYS
}

SERVICE_START_SCHEMA = probatio.Schema(
    {probatio.Required("beverage"): probatio.In(BEVERAGE_KEYS), **_TARGET_SCHEMA}
)
SERVICE_STOP_SCHEMA = probatio.Schema(
    {probatio.Required("beverage"): probatio.In(BEVERAGE_KEYS), **_TARGET_SCHEMA}
)
SERVICE_RAW_SCHEMA = probatio.Schema(
    {probatio.Required("value_base64"): cv.string, **_TARGET_SCHEMA}
)


def _all_coordinators(hass: HomeAssistant) -> list[DelonghiCoordinator]:
    """Every machine currently set up, across ALL config entries, once each.

    Read at call time rather than captured: the handlers used to close over one
    entry's list, which is half of why a two-entry account could not reach its
    first entry's machines at all.

    Deduplicated on the DSN, because the device registry is. Two entries over the
    same account produce two coordinators per machine but ONE device, so without
    this a single machine set up twice would be counted as several and the user
    told to choose between "Soul" and "Soul".

    Only loaded entries have machines that can take a command: while an entry
    unloads, its coordinators are on their way out.
    """
    seen: dict[str, DelonghiCoordinator] = {}
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        for coord in entry.runtime_data.coordinators:
            seen.setdefault(coord.device.dsn, coord)
    return list(seen.values())


def _named_devices(hass: HomeAssistant, call: ServiceCall) -> set[str] | None:
    """The device ids this call points at, or None if it points at nothing.

    None and the empty set mean different things, which is the reason for the
    return type: None is "no target was given" (fall back to the lone machine),
    an empty set is "a target was given and it matched no device" (refuse - the
    user asked for something specific and it is not there).

    Everything HA offers in the target picker of a service that declares
    `target:` is expanded here rather than refused, so a call arriving with
    `area_id: kitchen` is the UI working as designed, not misuse.
    """
    data = call.data
    if not any(data.get(key) for key in _TARGET_KEYS):
        return None

    devices: set[str] = set(data.get(ATTR_DEVICE_ID) or [])
    entity_ids = set(data.get(ATTR_ENTITY_ID) or [])
    areas = set(data.get(ATTR_AREA_ID) or [])
    floors = set(data.get(ATTR_FLOOR_ID) or [])
    labels = set(data.get(ATTR_LABEL_ID) or [])

    entities = er.async_get(hass)
    for entity_id in entity_ids:
        entry = entities.async_get(entity_id)
        if entry and entry.device_id:
            devices.add(entry.device_id)

    if floors or labels:
        areas.update(
            area.id
            for area in ar.async_get(hass).async_list_areas()
            if area.floor_id in floors or area.labels & labels
        )

    if areas or labels:
        registry = dr.async_get(hass)
        devices.update(
            device.id
            for device in registry.devices
            if device.area_id in areas or device.labels & labels
        )
        # An entity can override its device's area, so an area can hold a machine
        # whose device record points elsewhere. The same goes for its labels.
        devices.update(
            entry.device_id
            for entry in entities.entities.values()
            if entry.device_id and (entry.area_id in areas or entry.labels & labels)
        )
    return devices


def _resolve_targets(
    hass: HomeAssistant, call: ServiceCall
) -> list[DelonghiCoordinator]:
    """Which machines this call is for.

    Devices are matched on the DSN, which is what every platform already uses as
    its device-registry identifier (`{(DOMAIN, dsn)}`).

    Refusing is the point of this function. The previous behaviour sent a call to
    every machine of one config entry, so one espresso brewed a cup on each of
    them, silently - and the machines of any OTHER entry got nothing at all,
    since the second registration replaced the first entry's handlers.
    """
    known = _all_coordinators(hass)
    if not known:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_machine_configured"
        )
    machines = ", ".join(sorted(_label(hass, coord) for coord in known))

    device_ids = _named_devices(hass, call)
    if device_ids is None:
        if len(known) == 1:
            return known
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="target_required",
            translation_placeholders={"machines": machines},
        )

    by_dsn = {coord.device.dsn: coord for coord in known}
    registry = dr.async_get(hass)
    targets: list[DelonghiCoordinator] = []
    for device_id in sorted(device_ids):
        entry = registry.async_get(device_id)
        # `identifiers` is a set, so sort it: after a device merge an entry can
        # carry two of ours, and the machine picked must not vary between runs.
        dsns = sorted(
            ident
            for domain, ident in (entry.identifiers if entry else ())
            if domain == DOMAIN
        )
        coord = next((by_dsn[dsn] for dsn in dsns if dsn in by_dsn), None)
        if coord is not None:
            if coord not in targets:
                targets.append(coord)
            continue
        if dsns:
            # Ours, but its config entry is not loaded right now (disabled,
            # reloading, failed setup). Telling this user their own machine is
            # "not a De'Longhi machine" would send them hunting the wrong bug.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="machine_unavailable",
                translation_placeholders={
                    "device": _device_label(entry, device_id),
                    "machines": machines,
                },
            )
        if device_id in (call.data.get(ATTR_DEVICE_ID) or []):
            # Named outright, and it is not one of ours.
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="target_not_a_machine",
                translation_placeholders={
                    "device": _device_label(entry, device_id),
                    "machines": machines,
                },
            )
        # Swept in by an area or an entity: not an error on its own, the target
        # simply covered more than the machines. Only an EMPTY result is refused.

    if not targets:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="target_matched_no_machine",
            translation_placeholders={"machines": machines},
        )
    return targets


def _label(hass: HomeAssistant, coord: DelonghiCoordinator) -> str:
    """How a machine is named back to the user in an error.

    The device registry first, because that is the name the target picker shows.
    A user who renamed their machine to "Kitchen" must not be handed a list of
    cloud names ("Eletta Explore") they cannot find anywhere in the UI.
    """
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, coord.device.dsn), coord.config_entry.entry_id
    )
    if device is not None:
        named = device.name_by_user or device.name
        if named:
            return named
    return coord.device.name or coord.device.dsn


def _device_label(entry: dr.AnyDeviceEntry | None, device_id: str) -> str:
    """How a device-registry entry is named back to the user.

    Falls back to the raw id: ugly in a toast, but it is the only handle the
    user can act on when the registry has nothing.
    """
    if entry is None:
        return device_id
    return entry.name_by_user or entry.name or device_id


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions once, for the integration and not per account.

    They exist from startup on, whether or not an account is loaded, so an
    automation meets a translated error about its machine - never "action not
    found" because the cloud happened to be down.
    """
    # Build lookup for beverage_id by key
    bev_by_key = {b[1]: b[0] for b in BEVERAGES}

    async def _start_beverage(call: ServiceCall) -> None:
        bev_id = bev_by_key[call.data["beverage"]]
        await async_send_to_each(
            _resolve_targets(hass, call),
            lambda coord: coord.async_send_beverage(bev_id, ACTION_START),
        )

    async def _stop_beverage(call: ServiceCall) -> None:
        bev_id = bev_by_key[call.data["beverage"]]
        await async_send_to_each(
            _resolve_targets(hass, call),
            lambda coord: coord.async_send_beverage(bev_id, ACTION_STOP),
        )

    async def _send_raw(call: ServiceCall) -> None:
        value = call.data["value_base64"]
        try:
            frame = base64.b64decode(value)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_base64"
            ) from err
        if not frame:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_base64"
            )
        await async_send_to_each(
            _resolve_targets(hass, call),
            lambda coord: coord.async_send_raw(value),
        )

    for service, handler, schema in (
        (SERVICE_START_BEVERAGE, _start_beverage, SERVICE_START_SCHEMA),
        (SERVICE_STOP_BEVERAGE, _stop_beverage, SERVICE_STOP_SCHEMA),
        (SERVICE_SEND_RAW_COMMAND, _send_raw, SERVICE_RAW_SCHEMA),
    ):
        hass.services.async_register(DOMAIN, service, handler, schema=schema)
