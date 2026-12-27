"""States, commands and availability of the entities."""

import base64
from datetime import timedelta
import logging
from typing import Any

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.delonghi_coffeelink.binary_sensor import (
    DelonghiDecalcificationBinarySensor,
    DelonghiFilterBinarySensor,
    DelonghiWasteContainerBinarySensor,
    DelonghiWaterTankBinarySensor,
)
from custom_components.delonghi_coffeelink.const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    TRANSIENT_FAILURE_TOLERANCE,
)
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import (
    COFFEE_FRAME,
    ELETTA,
    SIGNATURE_APP_ID,
    SOUL,
    SOUL_STANDBY,
    FakeCloud,
    monitor_blob,
)


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(DEFAULT_SCAN_INTERVAL + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        "button", "press", {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def _switch(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call(
        "switch", service, {ATTR_ENTITY_ID: "switch.eletta_power"}, blocking=True
    )


def _state(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


def _frame(value: str) -> str:
    return base64.b64decode(value)[2:6].hex()


@pytest.fixture
def two_machines(cloud: FakeCloud, learned: None) -> FakeCloud:
    """A Soul and an Eletta that has been used with the official app once."""
    cloud.add_eletta()
    return cloud


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_states(
    hass: HomeAssistant, two_machines: FakeCloud, setup
) -> None:
    """What the machines publish, in the units and values used so far."""
    published = dt_util.utcnow().replace(microsecond=0)
    two_machines.properties[SOUL]["d302_monitor"]["data_updated_at"] = (
        published.isoformat().replace("+00:00", "Z")
    )
    two_machines.properties[SOUL]["d553_water_tot_qty"] = {"value": 123456}
    two_machines.properties[SOUL]["d701_tot_bev_bw"] = {
        "value": '{"latte": 2, "cappuccino": 3}'
    }
    await setup()

    beverages = _state(hass, "sensor.soul_total_black_beverages")
    assert beverages.state == "4638"
    assert beverages.attributes["state_class"] == "total_increasing"
    milk = _state(hass, "sensor.soul_total_coffee_milk_beverages")
    assert milk.state == "5"
    assert milk.attributes["latte"] == 2
    water = _state(hass, "sensor.soul_water_total_quantity")
    assert water.state == "123.456"
    assert water.attributes["unit_of_measurement"] == "L"
    assert water.attributes["device_class"] == "water"

    status = _state(hass, "sensor.soul_machine_status")
    assert status.state == "standby"
    assert status.attributes["progress"] == 100
    assert status.attributes["stale"] is False
    assert "switches" not in status.attributes
    assert _state(hass, "sensor.soul_status_last_published").state == (
        published.isoformat()
    )
    assert _state(hass, "sensor.soul_cloud_connection").state == "online"
    assert _state(hass, "sensor.soul_last_connected").state == (
        "2026-08-12T04:01:46+00:00"
    )
    assert _state(hass, "sensor.soul_software_version").state == "Millcore_demo 2.0.0"
    assert _state(hass, "sensor.soul_last_captured_command").state == "unknown"

    status = _state(hass, "sensor.eletta_machine_status")
    assert status.state == "ready"
    assert status.attributes["switches"] == "0x0000"
    assert status.attributes["alarms"] == "0x00000000"
    assert _state(hass, "sensor.eletta_status_last_published").state == "unknown"
    assert _state(hass, "sensor.eletta_last_connected").state == "unknown"
    session = _state(hass, "sensor.eletta_cloud_session_app_id")
    assert session.state == "0"
    assert session.attributes["holder"] == "free"
    assert session.attributes["session_id_source"] == "device_signature"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("app_id", "state", "holder"),
    [
        (str(SIGNATURE_APP_ID), str(SIGNATURE_APP_ID), "ha"),
        ("777", "777", "foreign"),
        (None, "unknown", "unknown"),
        ("garbage", "unknown", "unknown"),
    ],
)
async def test_who_holds_the_cloud_session(
    hass: HomeAssistant,
    two_machines: FakeCloud,
    setup,
    app_id: str | None,
    state: str,
    holder: str,
) -> None:
    """The slot the official app checks before it connects."""
    two_machines.properties[ELETTA]["app_id"]["value"] = app_id
    await setup()
    session = _state(hass, "sensor.eletta_cloud_session_app_id")
    assert session.state == state
    assert session.attributes["holder"] == holder


async def test_unreadable_values_become_unknown(
    hass: HomeAssistant,
    two_machines: FakeCloud,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    setup,
) -> None:
    """Reported once in the log; never a made-up number."""
    soul = two_machines.properties[SOUL]
    await setup()
    soul["d700_tot_bev_b"]["value"] = "n/a"
    soul["d302_monitor"]["value"] = "not a packet"
    two_machines.devices[0]["connected_at"] = "2026-08-12T04:01:46"
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert _state(hass, "sensor.soul_total_black_beverages").state == "unknown"
    assert caplog.text.count("value is not a plain integer") == 1
    status = _state(hass, "sensor.soul_machine_status")
    assert status.state == "unknown"
    assert "error" in status.attributes
    assert _state(hass, "sensor.soul_last_connected").state == "unknown"

    soul["d700_tot_bev_b"]["value"] = None
    del soul["software_version"]
    await _poll(hass, freezer)
    assert _state(hass, "sensor.soul_total_black_beverages").state == "unknown"
    assert _state(hass, "sensor.soul_software_version").state == "unknown"

    del soul["d700_tot_bev_b"]
    await _poll(hass, freezer)
    assert _state(hass, "sensor.soul_total_black_beverages").state == "unknown"


async def test_an_old_status_is_not_reported_as_current(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """Polling proves that the cloud answers, not that the machine does."""
    old = dt_util.utcnow() - timedelta(hours=44)
    cloud.properties[SOUL]["d302_monitor"]["data_updated_at"] = old.isoformat()
    await setup()
    status = _state(hass, "sensor.soul_machine_status")
    assert status.state == "unknown"
    assert status.attributes["stale"] is True


@pytest.mark.parametrize(
    ("switches", "alarms", "on"),
    [
        (0, 0, set()),
        (0, 1 << 0, {"water_tank_empty"}),
        (1 << 4, 0, {"water_tank_empty"}),
        (0, 1 << 1, {"waste_container_full"}),
        (1 << 3, 0, {"waste_container_full"}),
        (0, 1 << 2, {"decalcification_needed"}),
        (0, 1 << 3, {"filter_change_needed"}),
        (0, 1 << 16, set()),
    ],
)
async def test_maintenance_alarms(
    hass: HomeAssistant,
    two_machines: FakeCloud,
    setup,
    switches: int,
    alarms: int,
    on: set[str],
) -> None:
    """Each bit reaches the right entity, and only that one."""
    two_machines.properties[ELETTA] |= {
        "d302_monitor_machine": {"value": monitor_blob(7, switches, alarms)},
        "d512_percentage_to_deca": {"value": "12"},
        "d551_cnt_coffee_fondi": {"value": 7},
    }
    await setup()
    for key in (
        "water_tank_empty",
        "waste_container_full",
        "decalcification_needed",
        "filter_change_needed",
    ):
        state = _state(hass, f"binary_sensor.eletta_{key}")
        assert state.state == ("on" if key in on else "off"), key
        assert state.attributes["device_class"] == "problem"
    tank = _state(hass, "binary_sensor.eletta_water_tank_empty").attributes
    assert tank["water_low_alarm"] is bool(alarms >> 16 & 1)
    waste = _state(hass, "binary_sensor.eletta_waste_container_full").attributes
    assert waste["grounds_counter"] == 7
    descale = _state(hass, "binary_sensor.eletta_decalcification_needed").attributes
    assert descale["decalc_percentage"] == 12


@pytest.mark.parametrize(
    ("percentage", "state"),
    [(90, "on"), ("89", "off"), (None, "off"), ("n/a", "off")],
)
async def test_descaling_is_also_due_by_percentage(
    hass: HomeAssistant, two_machines: FakeCloud, setup, percentage: Any, state: str
) -> None:
    """The counter runs ahead of the alarm."""
    two_machines.properties[ELETTA]["d512_percentage_to_deca"] = {"value": percentage}
    await setup()
    entity = _state(hass, "binary_sensor.eletta_decalcification_needed")
    assert entity.state == state


async def test_alarms_without_a_readable_monitor_are_unavailable(
    hass: HomeAssistant, two_machines: FakeCloud, setup
) -> None:
    """No alarm bits is not the same as no alarm."""
    two_machines.properties[ELETTA]["d302_monitor_machine"]["value"] = None
    entry = await setup()
    for key in (
        "water_tank_empty",
        "waste_container_full",
        "decalcification_needed",
        "filter_change_needed",
    ):
        assert _state(hass, f"binary_sensor.eletta_{key}").state == "unavailable"
    # Nor would the entities claim anything if they were asked regardless.
    coord = entry.runtime_data.coordinators[1]
    for entity in (
        DelonghiWaterTankBinarySensor(coord),
        DelonghiWasteContainerBinarySensor(coord),
        DelonghiDecalcificationBinarySensor(coord),
        DelonghiFilterBinarySensor(coord),
    ):
        assert entity.is_on is None
        assert entity.extra_state_attributes == {}


async def test_only_what_a_machine_publishes_becomes_a_sensor(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """A counter the model does not have would stay unknown for ever."""
    del cloud.properties[SOUL]["software_version"]
    del cloud.properties[SOUL]["d700_tot_bev_b"]
    await setup()
    assert hass.states.get("sensor.soul_software_version") is None
    assert hass.states.get("sensor.soul_total_black_beverages") is None
    assert _state(hass, "sensor.soul_total_tea").state != "unknown"


@pytest.mark.parametrize(
    ("entity", "frame"),
    [
        ("espresso", "83f00101"),
        ("stop", "83f01002"),
        ("wake", "840f0201"),
        ("standby", "840f0101"),
        ("profile_1", "a9f001"),
    ],
)
async def test_soul_buttons(
    hass: HomeAssistant, cloud: FakeCloud, setup, entity: str, frame: str
) -> None:
    """One press, one frame, and the frame is the one for that button."""
    await setup()
    await _press(hass, f"button.soul_{entity}")
    (command,) = cloud.commands(SOUL)
    assert _frame(command).startswith(frame)


async def test_eletta_replays_the_learned_drink_behind_a_session(
    hass: HomeAssistant, two_machines: FakeCloud, setup
) -> None:
    """Session first, with the id of the machine; then the frame of the app."""
    await setup()
    await _press(hass, "button.eletta_coffee")
    names = [name for dsn, name, _ in two_machines.writes if dsn == ELETTA]
    assert names == ["app_device_connected", "app_data_request"]
    assert two_machines.properties[ELETTA]["app_id"]["value"] == str(SIGNATURE_APP_ID)
    (command,) = two_machines.commands(ELETTA)
    sent, learned = base64.b64decode(command), base64.b64decode(COFFEE_FRAME)
    # Only the timestamp (four bytes before the signature) is fresh.
    assert sent[:-8] == learned[:-8]
    assert sent[-4:] == learned[-4:]


async def test_power_switch(
    hass: HomeAssistant, two_machines: FakeCloud, freezer: FrozenDateTimeFactory, setup
) -> None:
    """Shows the request until the machine confirms it."""
    two_machines.properties[ELETTA]["d302_monitor_machine"]["value"] = monitor_blob(0)
    await setup()
    assert _state(hass, "switch.eletta_power").state == "off"

    await _switch(hass, "turn_on")
    state = _state(hass, "switch.eletta_power")
    assert state.state == "on"
    assert state.attributes["requested"] == "on"
    assert state.attributes["machine_status"] == "standby"
    # A machine in deep standby is nudged before the wake.
    refresh, wake = two_machines.commands(ELETTA)
    assert _frame(refresh) == "840f0302"
    assert _frame(wake) == "840f0201"

    two_machines.properties[ELETTA]["d302_monitor_machine"]["value"] = monitor_blob(7)
    await _poll(hass, freezer)
    state = _state(hass, "switch.eletta_power")
    assert state.state == "on"
    assert state.attributes["requested"] is None

    await _switch(hass, "turn_off")
    assert _state(hass, "switch.eletta_power").state == "off"
    assert _frame(two_machines.commands(ELETTA)[-1]) == "840f0101"


@pytest.mark.parametrize(
    "failure",
    [aiohttp.ClientConnectionError("no route"), TimeoutError(), 502, 401],
)
async def test_a_failed_command_is_reported_and_not_shown_as_done(
    hass: HomeAssistant, two_machines: FakeCloud, setup, failure: Any
) -> None:
    """A network error used to surface as an unexpected error."""
    two_machines.properties[ELETTA]["d302_monitor_machine"]["value"] = monitor_blob(0)
    await setup()
    # Get the session out of the way, so that only the command fails.
    await _press(hass, "button.eletta_standby")
    two_machines.write_failure = failure
    with pytest.raises(HomeAssistantError) as err:
        await _switch(hass, "turn_on")
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "command_failed"
    assert err.value.translation_placeholders is not None
    assert err.value.translation_placeholders["name"] == "Eletta"
    state = _state(hass, "switch.eletta_power")
    assert state.state == "off"
    assert state.attributes["requested"] is None


async def test_short_outages_are_bridged_and_long_ones_shown(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    setup,
) -> None:
    """All entities with a state go together, and the log says it once each way."""
    await setup()
    entities = (
        "switch.soul_power",
        "sensor.soul_machine_status",
        "sensor.soul_total_tea",
    )
    caplog.set_level("INFO")
    caplog.clear()

    cloud.failure = 503
    for _ in range(TRANSIENT_FAILURE_TOLERANCE):
        await _poll(hass, freezer)
        assert "unavailable" not in {_state(hass, item).state for item in entities}
    assert caplog.text.count("poll failed") == 1
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert {_state(hass, item).state for item in entities} == {"unavailable"}
    assert caplog.text.count("is unavailable") == 1

    cloud.failure = None
    await _poll(hass, freezer)
    assert "unavailable" not in {_state(hass, item).state for item in entities}
    assert caplog.text.count("recovered") == 1
    assert not [
        record
        for record in caplog.records
        if record.name.startswith("custom_components") and record.levelno > logging.INFO
    ]

    # A blip that never reached the entities is reported and closed as well.
    caplog.clear()
    cloud.failure = 503
    await _poll(hass, freezer)
    cloud.failure = None
    await _poll(hass, freezer)
    assert caplog.text.count("poll recovered") == 1


async def test_a_button_pressed_during_a_long_outage_reports_its_failure(
    hass: HomeAssistant, cloud: FakeCloud, freezer: FrozenDateTimeFactory, setup
) -> None:
    """An unavailable button would be skipped without a word by Home Assistant."""
    await setup()
    before = _state(hass, "button.soul_standby")
    cloud.failure = 503
    for _ in range(TRANSIENT_FAILURE_TOLERANCE + 2):
        await _poll(hass, freezer)
    assert _state(hass, "switch.soul_power").state == "unavailable"
    with pytest.raises(HomeAssistantError) as err:
        await _press(hass, "button.soul_standby")
    assert err.value.translation_key == "command_failed"

    # Writing may well work again before the next poll does.
    cloud.failure = None
    await _press(hass, "button.soul_standby")
    assert len(cloud.commands(SOUL)) == 1
    assert before.state == "unknown"


async def test_an_offline_machine_refuses_commands(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """The cloud would accept the command and never deliver it."""
    cloud.devices[0]["connection_status"] = "Offline"
    await setup()
    assert _state(hass, "sensor.soul_cloud_connection").state == "offline"
    with pytest.raises(HomeAssistantError) as err:
        await _press(hass, "button.soul_espresso")
    assert err.value.translation_key == "machine_offline"
    assert cloud.commands(SOUL) == []


async def test_entity_registry_defaults(
    hass: HomeAssistant,
    two_machines: FakeCloud,
    entity_registry: er.EntityRegistry,
    setup,
) -> None:
    """Debugging aids stay out of the way until someone needs them."""
    entry = await setup()
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    disabled = {
        item.unique_id.partition("_")[2] for item in entities if item.disabled_by
    }
    assert disabled == {
        "cloud_session_app_id",
        "dump_recipes",
        "last_captured_command",
    }
    categories = {
        item.unique_id.partition("_")[2]: item.entity_category for item in entities
    }
    assert {k for k, v in categories.items() if v is EntityCategory.DIAGNOSTIC} == {
        *disabled,
        "connection_status",
        "last_connected",
        "monitor_published",
        "software_version",
    }
    assert categories["set_profile_1"] is EntityCategory.CONFIG


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_recipe_dump_reaches_the_log_only(
    hass: HomeAssistant, cloud: FakeCloud, caplog: pytest.LogCaptureFixture, setup
) -> None:
    """A debugging aid that must not talk to the machine."""
    await setup()
    await _press(hass, "button.soul_dump_recipe_datapoints")
    assert "recipe datapoint dump" in caplog.text
    assert cloud.commands(SOUL) == []


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_using_the_app_once_teaches_the_signature(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    setup,
) -> None:
    """The one thing only the user can do is asked for, and cleared by itself."""
    cloud.add_eletta()
    entry = await setup()
    issue_id = f"signature_not_learned_{ELETTA}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"name": "Eletta"}
    assert not issue_registry.async_get_issue(DOMAIN, f"signature_not_learned_{SOUL}")

    cloud.properties[ELETTA]["app_data_request"] = {
        "value": f"{COFFEE_FRAME}\n",
        "data_updated_at": "t1",
    }
    cloud.properties[ELETTA]["app_data_response"] = {
        "value": COFFEE_FRAME,
        "data_updated_at": "t1",
    }
    await _poll(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    captured = _state(hass, "sensor.eletta_last_captured_command")
    assert captured.state == COFFEE_FRAME
    assert captured.attributes["origin"] == "app"
    assert captured.attributes["last_machine_response_at"] == "t1"

    # The next start knows it without the app.
    assert entry.runtime_data.coordinators[1].uses_device_cloud_app_id


async def test_the_issue_leaves_with_the_account(
    hass: HomeAssistant, cloud: FakeCloud, issue_registry: ir.IssueRegistry, setup
) -> None:
    """Nothing is left behind that nobody can solve any more."""
    cloud.add_eletta()
    entry = await setup()
    assert len(issue_registry.issues) == 1
    await hass.config_entries.async_remove(entry.entry_id)
    assert not issue_registry.issues


async def test_the_keepalive_is_the_only_unasked_write(
    hass: HomeAssistant, two_machines: FakeCloud, freezer: FrozenDateTimeFactory, setup
) -> None:
    """Polling never commands a machine, and never opens a session on an Eletta."""
    await setup()
    for _ in range(3):
        await _poll(hass, freezer)
    assert {(dsn, name) for dsn, name, _ in two_machines.writes} == {
        (SOUL, "device_connected")
    }
    assert two_machines.properties[SOUL]["d302_monitor"]["value"] == SOUL_STANDBY
