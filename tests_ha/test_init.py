"""Setup, unload, machines that come and go, and what an update must preserve."""

import asyncio
from typing import Any
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.delonghi_coffeelink.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PROJECT_URL,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import ELETTA, EMAIL, PASSWORD, SOUL, FakeCloud


async def _poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float = 0
) -> None:
    """Let the next poll happen, optionally after a longer pause."""
    freezer.tick(seconds or DEFAULT_SCAN_INTERVAL + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_setup_and_unload(hass: HomeAssistant, cloud: FakeCloud, setup) -> None:
    """The entry loads, unloads without leftovers and loads again."""
    entry = await setup()
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert {state.state for state in hass.states.async_all()} == {"unavailable"}

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_the_device_page(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, setup
) -> None:
    """The machine is described by what the cloud knows about it."""
    entry = await setup()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, SOUL), entry.entry_id
    )
    assert device is not None
    assert device.name == "Soul"
    assert device.manufacturer == "De'Longhi"
    assert device.model == "DL-millcore"
    assert device.sw_version == "ADA 1.5.3"
    assert device.serial_number == SOUL
    assert device.configuration_url == PROJECT_URL


async def test_an_entry_from_before_the_region_field_still_loads(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    """Such entries have always meant the European cloud."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=EMAIL.lower(),
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert dict(entry.data) == {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}


async def test_entities_keep_their_unique_ids(
    hass: HomeAssistant, cloud: FakeCloud, entity_registry: er.EntityRegistry, setup
) -> None:
    """History, dashboards and automations hang on these; they must never move."""
    cloud.add_eletta()
    entry = await setup()
    ids = {
        (item.domain, item.unique_id)
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
    for dsn in (SOUL, ELETTA):
        assert {
            ("switch", f"{dsn}_power"),
            ("button", f"{dsn}_wake"),
            ("button", f"{dsn}_standby"),
            ("button", f"{dsn}_stop"),
            ("button", f"{dsn}_start_espresso"),
            ("button", f"{dsn}_dump_recipes"),
            ("sensor", f"{dsn}_software_version"),
            ("sensor", f"{dsn}_connection_status"),
            ("sensor", f"{dsn}_last_connected"),
            ("sensor", f"{dsn}_machine_status"),
            ("sensor", f"{dsn}_monitor_published"),
            ("sensor", f"{dsn}_last_captured_command"),
        } <= ids
    assert ("sensor", f"{SOUL}_total_beverages") in ids
    assert ("button", f"{SOUL}_set_profile_1") in ids
    assert ("sensor", f"{ELETTA}_cloud_session_app_id") in ids
    for key in (
        "water_tank_empty",
        "waste_container_full",
        "decalcification_needed",
        "filter_change_needed",
    ):
        assert ("binary_sensor", f"{ELETTA}_{key}") in ids
        assert ("binary_sensor", f"{SOUL}_{key}") not in ids


@pytest.mark.parametrize(
    ("failure", "login"),
    [
        (aiohttp.ClientConnectionError("no route"), None),
        (TimeoutError(), None),
        (503, None),
        (None, {"errorCode": 500001, "errorMessage": "General Server Error"}),
    ],
)
async def test_an_unreachable_cloud_is_retried(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer: FrozenDateTimeFactory,
    setup,
    failure: Any,
    login: Any,
) -> None:
    """A start without internet used to need a manual reload."""
    healthy = cloud.login
    cloud.failure, cloud.login = failure, login or healthy
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "cloud_unreachable"
    assert not hass.config_entries.flow.async_progress()

    cloud.failure, cloud.login = None, healthy
    await _poll(hass, freezer)
    assert entry.state is ConfigEntryState.LOADED


async def test_an_account_without_machines_is_retried(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """An empty list is what a cloud hiccup looks like, too."""
    cloud.devices = []
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "no_devices"


async def test_an_unknown_model_says_so(
    hass: HomeAssistant, cloud: FakeCloud, setup
) -> None:
    """No known command channel: not a connection problem, and not silent."""
    cloud.devices[0]["oem_model"] = "DL-future"
    del cloud.properties[SOUL]["data_request"]
    entry = await setup()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "no_command_channel"
    assert entry.error_reason_translation_placeholders == {
        "name": "Soul",
        "model": "DL-future",
    }


async def test_a_new_machine_appears_by_itself(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    setup,
) -> None:
    """No reload and no extra request: every poll lists the machines anyway."""
    entry = await setup()
    assert hass.states.get("switch.eletta_power") is None

    cloud.add_eletta()
    # Its first poll fails; it is tried again instead of being forgotten.
    properties = cloud.properties.pop(ELETTA)
    cloud.properties[ELETTA] = {}
    await _poll(hass, freezer)
    assert hass.states.get("switch.eletta_power") is None

    cloud.properties[ELETTA] = properties
    await _poll(hass, freezer)
    assert hass.states.get("switch.eletta_power").state == "on"
    assert hass.states.get("binary_sensor.eletta_water_tank_empty").state == "off"
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, ELETTA), entry.entry_id
    )

    # It polls on its own from here on.
    cloud.properties[ELETTA]["d302_monitor_machine"]["value"] = None
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert hass.states.get("binary_sensor.eletta_water_tank_empty").state == (
        "unavailable"
    )


@pytest.mark.parametrize("listed", [0, 1])
async def test_a_machine_off_the_list_is_never_removed_by_itself(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup,
    listed: int,
) -> None:
    """An empty or partial list, even for days, must not cost names and entities."""
    cloud.add_eletta()
    entry = await setup()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ELETTA), entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(device.id, name_by_user="Kitchen")
    entities = set(entity_registry.entities)

    everything, cloud.devices = cloud.devices, cloud.devices[:listed]
    for _ in range(3):
        await _poll(hass, freezer, 86400)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _poll(hass, freezer, 86400)

    cloud.devices = everything
    await _poll(hass, freezer)
    if not listed:  # the setup is waiting for its next attempt
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert set(entity_registry.entities) == entities
    found = device_registry.async_get(device.id)
    assert found is not None
    assert found.name_by_user == "Kitchen"
    assert hass.states.get("switch.eletta_power").state == "on"


async def test_only_a_machine_off_the_account_can_be_deleted_by_hand(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    hass_ws_client: WebSocketGenerator,
    setup,
) -> None:
    """The delete button of the device page."""
    assert await async_setup_component(hass, "config", {})
    cloud.add_eletta()
    entry = await setup()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ELETTA), entry.entry_id
    )
    assert device is not None
    client = await hass_ws_client(hass)

    async def _delete() -> bool:
        await client.send_json_auto_id(
            {"type": "config/device_registry/remove", "device_id": device.id}
        )
        return (await client.receive_json())["success"]

    assert not await _delete()
    gone = entry.runtime_data.coordinators[1]
    eletta = cloud.devices.pop()
    await _poll(hass, freezer)
    assert await _delete()
    assert device_registry.async_get(device.id) is None
    assert hass.states.get("switch.eletta_power") is None

    # It is not polled any more, and it is not a target either.
    cloud.requests.clear()
    await _poll(hass, freezer)
    assert any(SOUL in request for request in cloud.requests)
    assert not any(ELETTA in request for request in cloud.requests)
    assert len(entry.runtime_data.coordinators) == 1
    with pytest.raises(HomeAssistantError):
        await gone.async_send_wake()
    assert cloud.commands(ELETTA) == []

    # Registered again later, it is a new machine.
    cloud.devices.append(eletta)
    await _poll(hass, freezer)
    assert hass.states.get("switch.eletta_power").state == "on"


async def test_a_refused_password_while_running_leads_to_reauth(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer: FrozenDateTimeFactory,
    setup,
) -> None:
    """Noticed when the token runs out and the login is due again."""
    await setup()
    cloud.login = {"errorCode": 403042, "errorMessage": "Invalid LoginID"}
    await _poll(hass, freezer, 3600)
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert hass.states.get("switch.soul_power").state == "unavailable"


async def test_the_log_names_no_account_and_no_serial_number(
    hass: HomeAssistant,
    cloud: FakeCloud,
    learned: None,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    setup,
) -> None:
    """The README asks for the debug log in public issues."""
    caplog.set_level("DEBUG")
    cloud.add_eletta()
    cloud.devices[1]["product_name"] = ELETTA
    entry = await setup()
    for coord in entry.runtime_data.coordinators:
        await coord.async_send_wake()
        coord.log_recipe_datapoints()
    cloud.failure = 503
    for _ in range(5):
        await _poll(hass, freezer)
    cloud.failure = None
    await _poll(hass, freezer)

    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components")
    ]
    assert any("dsn=...0002" in message for message in ours)
    for secret in (SOUL, ELETTA, EMAIL, PASSWORD, "auth_token", "jwt"):
        assert not [message for message in ours if secret in message], secret


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        ({"errorCode": 403120, "errorMessage": "Account temporarily locked"}, None),
        (None, 401),
    ],
)
async def test_no_login_loop(
    hass: HomeAssistant,
    cloud: FakeCloud,
    freezer: FrozenDateTimeFactory,
    setup,
    answer: dict[str, Any] | None,
    failure: int | None,
) -> None:
    """A locked account or a refused fresh token must not mean a login per poll."""
    await setup()
    accepted = cloud.login
    cloud.login = answer or accepted
    cloud.failure = failure
    await _poll(hass, freezer, 3600)
    cloud.logins = 0
    for _ in range(20):  # ten minutes
        await _poll(hass, freezer)
    assert 1 <= cloud.logins <= 3
    # Not a question of the password, so nobody is asked for one.
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    cloud.login, cloud.failure = accepted, None
    for _ in range(11):
        await _poll(hass, freezer)
    assert hass.states.get("switch.soul_power").state == "off"


async def test_a_token_revoked_later_costs_one_login(
    hass: HomeAssistant, cloud: FakeCloud, freezer: FrozenDateTimeFactory, setup
) -> None:
    """The next poll is back in, and two machines do not log in twice."""
    cloud.add_eletta()
    await setup()
    await _poll(hass, freezer, 600)
    cloud.logins = 0
    cloud.failure = 401
    await _poll(hass, freezer)
    cloud.failure = None
    await _poll(hass, freezer)
    await _poll(hass, freezer)
    assert cloud.logins == 1
    assert hass.states.get("switch.soul_power").state == "off"


async def test_an_outage_while_logging_in_does_not_pause(
    hass: HomeAssistant, cloud: FakeCloud, freezer: FrozenDateTimeFactory, setup
) -> None:
    """Without an answer nothing was refused: back with the next poll."""
    await setup()
    cloud.failure = aiohttp.ClientConnectionError("no route")
    await _poll(hass, freezer, 3600)
    cloud.failure = None
    cloud.logins = 0
    await _poll(hass, freezer)
    assert cloud.logins == 1
    assert hass.states.get("switch.soul_power").state == "off"


async def test_unloading_ends_a_connect_that_is_still_running(
    hass: HomeAssistant, cloud: FakeCloud, learned: None, setup
) -> None:
    """The handshake can take minutes; it must not outlive its entry."""
    cloud.add_eletta()
    entry = await setup()
    coord = entry.runtime_data.coordinators[1]
    blocked = asyncio.Event()

    async def _never(*args: Any) -> None:
        blocked.set()
        await asyncio.Future()

    with patch.object(entry.runtime_data.client, "async_post_cloud_session", _never):
        press = hass.async_create_task(coord.async_send_wake())
        await blocked.wait()
        connect = coord._session_cold_task
        assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.wait({press, connect})
    assert connect.cancelled()
    # The caller reads why its command was lost instead of ending without a word.
    assert isinstance(press.exception(), HomeAssistantError)
    assert cloud.commands(ELETTA) == []
