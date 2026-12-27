"""Diagnostics help to support a model and give nothing personal away."""

import json

import pytest
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import COFFEE_FRAME, ELETTA, EMAIL, PASSWORD, SOUL, FakeCloud


@pytest.mark.usefixtures("learned")
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    cloud: FakeCloud,
    setup,
) -> None:
    """Readable values for what the integration knows, only a type for the rest."""
    assert await async_setup_component(hass, "diagnostics", {})
    cloud.add_eletta()
    cloud.properties[SOUL]["d280_mchn_sett_pin"] = {"value": 2468}
    entry = await setup()
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert result["entry_data"]["region"] == "eu"
    soul, eletta = result["machines"]
    assert soul["oem_model"] == "DL-millcore"
    assert soul["command_property"] == "data_request"
    assert soul["monitor"]["status_name"] == "standby"
    assert soul["properties"]["d700_tot_bev_b"]["value"] == 4638
    assert soul["properties"]["d280_mchn_sett_pin"]["value"] == "int"
    assert eletta["learned_start_frames"] == [2]
    assert eletta["uses_device_cloud_app_id"] is True
    assert eletta["properties"]["d270_serialnumber"]["value"] == (
        "str, 19 characters"
    )

    text = json.dumps(result)
    for secret in (
        EMAIL,
        PASSWORD,
        SOUL,
        ELETTA,
        "192.0.2.1",
        "2468",
        "SERIAL-OF-THE-OWNER",
        COFFEE_FRAME,
    ):
        assert secret not in text, secret
