"""The actions, called the way an automation calls them."""

import base64
from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.delonghi_coffeelink.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component

from .conftest import ELETTA, SOUL, FakeCloud

SERVICES = {"start_beverage", "stop_beverage", "send_raw_command"}
# <0x0d> <length> 83 f0 <beverage> <action>
ESPRESSO_START = "83f00101"
ESPRESSO_STOP = "83f00102"


def _frame(value: str) -> str:
    return base64.b64decode(value)[2:6].hex()


async def _call(hass: HomeAssistant, service: str, data: dict[str, Any]) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)
    await hass.async_block_till_done()


async def test_the_actions_exist_without_any_account(hass: HomeAssistant) -> None:
    """An automation gets a readable answer, not "action not found"."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert set(hass.services.async_services_for_domain(DOMAIN)) == SERVICES
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "start_beverage", {"beverage": "espresso"})
    assert err.value.translation_key == "no_machine_configured"


async def test_the_actions_outlive_their_accounts(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """Unloading, reloading and deleting an account leaves them registered."""
    entry = await setup()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert set(hass.services.async_services_for_domain(DOMAIN)) == SERVICES
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "start_beverage", {"beverage": "espresso"})
    assert err.value.translation_key == "no_machine_configured"

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, "start_beverage", {"beverage": "espresso"})
    assert [_frame(value) for value in cloud.commands(SOUL)] == [ESPRESSO_START]

    await hass.config_entries.async_remove(entry.entry_id)
    assert set(hass.services.async_services_for_domain(DOMAIN)) == SERVICES


async def test_the_only_machine_needs_no_target(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """Automations written for one machine keep working as they are."""
    await setup()
    await _call(hass, "start_beverage", {"beverage": "espresso"})
    await _call(hass, "stop_beverage", {"beverage": "espresso"})
    await _call(hass, "send_raw_command", {"value_base64": "DQ2D8A=="})
    start, stop, raw = cloud.commands(SOUL)
    assert _frame(start) == ESPRESSO_START
    assert _frame(stop) == ESPRESSO_STOP
    assert raw == "DQ2D8A=="


@pytest.mark.parametrize("value", ["A", "!!!"])
async def test_a_raw_command_that_is_no_base64_is_refused(
    hass: HomeAssistant, cloud: FakeCloud, setup, value: str
) -> None:
    """The cloud would take it and the machine ignore it, without a word."""
    await setup()
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "send_raw_command", {"value_base64": value})
    assert err.value.translation_key == "invalid_base64"
    assert cloud.commands(SOUL) == []


@pytest.fixture
async def machines(
    hass: HomeAssistant,
    cloud: FakeCloud,
    learned: None,
    device_registry: dr.DeviceRegistry,
    setup,
) -> dict[str, str]:
    """Two machines on one account; returns their device ids."""
    cloud.add_eletta()
    entry = await setup()
    devices = {}
    for dsn in (SOUL, ELETTA):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, dsn), entry.entry_id
        )
        assert device is not None
        devices[dsn] = device.id
    return devices


async def test_two_machines_need_a_target(
    hass: HomeAssistant, cloud: FakeCloud, machines: dict[str, str]
) -> None:
    """One cup asked for must never be one cup on every machine."""
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "start_beverage", {"beverage": "espresso"})
    assert err.value.translation_key == "target_required"
    assert err.value.translation_placeholders == {"machines": "Eletta, Soul"}
    assert cloud.commands(SOUL) == cloud.commands(ELETTA) == []


@pytest.mark.parametrize("kind", ["device", "entity", "area", "floor", "label"])
async def test_every_kind_of_target_reaches_its_machine(
    hass: HomeAssistant,
    cloud: FakeCloud,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
    machines: dict[str, str],
    kind: str,
) -> None:
    """Whatever the target picker offers has to work."""
    floor = floor_registry.async_create("Ground")
    area = area_registry.async_create("Kitchen", floor_id=floor.floor_id)
    label = label_registry.async_create("Coffee")
    device_registry.async_update_device(
        machines[SOUL], area_id=area.id, labels={label.label_id}
    )
    target = {
        "device": {"device_id": machines[SOUL]},
        "entity": {"entity_id": "switch.soul_power"},
        "area": {"area_id": area.id},
        "floor": {"floor_id": floor.floor_id},
        "label": {"label_id": label.label_id},
    }[kind]
    await hass.services.async_call(
        DOMAIN, "start_beverage", {"beverage": "espresso"}, blocking=True, target=target
    )
    assert [_frame(value) for value in cloud.commands(SOUL)] == [ESPRESSO_START]
    assert cloud.commands(ELETTA) == []


async def test_wrong_targets_are_named(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    machines: dict[str, str],
) -> None:
    """Every refusal says what is wrong, and nothing is brewed."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    kettle = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", SOUL)}, name="Kettle"
    )
    absent = MockConfigEntry(domain=DOMAIN, unique_id="someone@example.com")
    absent.add_to_hass(hass)
    unloaded = device_registry.async_get_or_create(
        config_entry_id=absent.entry_id, identifiers={(DOMAIN, "X")}, name="Office"
    )
    for target, key in (
        ({"device_id": kettle.id}, "target_not_a_machine"),
        ({"device_id": "unknown"}, "target_not_a_machine"),
        ({"device_id": unloaded.id}, "machine_unavailable"),
        ({"area_id": "garage"}, "target_matched_no_machine"),
        ({"entity_id": "light.none"}, "target_matched_no_machine"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, "start_beverage", {"beverage": "espresso", **target})
        assert err.value.translation_key == key, target
    assert cloud.commands(SOUL) == cloud.commands(ELETTA) == []


async def test_which_machine_a_disabled_entity_or_all_means(
    hass: HomeAssistant,
    cloud: FakeCloud,
    entity_registry: er.EntityRegistry,
    machines: dict[str, str],
) -> None:
    """A disabled entity still names its machine; "all" never means every machine."""
    disabled = "button.eletta_dump_recipe_datapoints"
    entry = entity_registry.async_get(disabled)
    assert entry is not None
    assert entry.disabled
    await _call(hass, "stop_beverage", {"beverage": "coffee", "entity_id": disabled})
    assert (len(cloud.commands(SOUL)), len(cloud.commands(ELETTA))) == (0, 1)

    for target in ("all", "none"):
        with pytest.raises(ServiceValidationError) as err:
            await _call(
                hass, "start_beverage", {"beverage": "coffee", "entity_id": target}
            )
        assert err.value.translation_key == "target_matched_no_machine"
    assert (len(cloud.commands(SOUL)), len(cloud.commands(ELETTA))) == (0, 1)


async def test_the_same_machine_on_two_accounts_brews_once(
    hass: HomeAssistant,
    cloud: FakeCloud,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    setup,
) -> None:
    """Two members of a household, one machine: whatever is named, it is one cup."""
    first = await setup()
    second = MockConfigEntry(
        domain=DOMAIN,
        unique_id="other@example.com",
        data={**first.data, "email": "other@example.com"},
    )
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    area = area_registry.async_create("Kitchen")
    for device in list(device_registry.devices):
        device_registry.async_update_device(device.id, area_id=area.id)

    for target in ({}, {"area_id": area.id}):
        await _call(hass, "start_beverage", {"beverage": "espresso", **target})
    assert len(cloud.commands(SOUL)) == 2

    # One account unloaded: the machine is still reachable through the other.
    assert await hass.config_entries.async_unload(first.entry_id)
    await _call(hass, "start_beverage", {"beverage": "espresso", "area_id": area.id})
    assert len(cloud.commands(SOUL)) == 3


async def test_an_excluded_target_is_refused_not_ignored(
    hass: HomeAssistant, cloud: FakeCloud, machines: dict[str, str]
) -> None:
    """Ignoring the exclusion would brew on the very machine it names."""
    with pytest.raises(probatio.Invalid):
        await _call(
            hass,
            "start_beverage",
            {
                "beverage": "espresso",
                "device_id": list(machines.values()),
                "exclude": {"device_id": [machines[SOUL]]},
            },
        )
    assert cloud.commands(SOUL) == cloud.commands(ELETTA) == []


async def test_one_failing_machine_does_not_cost_the_other_its_command(
    hass: HomeAssistant, cloud: FakeCloud, machines: dict[str, str]
) -> None:
    """The failure is reported after everyone has been served."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    entry.runtime_data.coordinators[0].device.connection_status = "Offline"
    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            "start_beverage",
            {"beverage": "coffee", "device_id": list(machines.values())},
        )
    assert err.value.translation_key == "machine_offline"
    assert err.value.translation_placeholders == {"name": "Soul"}
    assert cloud.commands(SOUL) == []
    assert len(cloud.commands(ELETTA)) == 1
