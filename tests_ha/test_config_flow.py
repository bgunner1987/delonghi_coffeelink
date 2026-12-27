"""Every step of the config flow, each with recovery from every error."""

from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.delonghi_coffeelink.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_REGION,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import EMAIL, PASSWORD, FakeCloud

USER_INPUT = {CONF_EMAIL: f" {EMAIL} ", CONF_PASSWORD: PASSWORD, CONF_REGION: "us"}


def _refused(cloud: FakeCloud) -> None:
    cloud.login = {"errorCode": 403042, "errorMessage": "Invalid LoginID"}


def _rate_limited(cloud: FakeCloud) -> None:
    cloud.login = {"errorCode": 403048, "errorMessage": "API rate limit exceeded"}


def _no_network(cloud: FakeCloud) -> None:
    cloud.failure = aiohttp.ClientConnectionError("no route")


def _cloud_down(cloud: FakeCloud) -> None:
    cloud.failure = 503


def _no_machine(cloud: FakeCloud) -> None:
    cloud.devices = []


def _surprise(cloud: FakeCloud) -> None:
    cloud.failure = RuntimeError("surprise")


ERRORS = pytest.mark.parametrize(
    ("arrange", "error"),
    [
        (_refused, "invalid_auth"),
        (_rate_limited, "cannot_connect"),
        (_no_network, "cannot_connect"),
        (_cloud_down, "cannot_connect"),
        (_no_machine, "no_devices"),
        (_surprise, "unknown"),
    ],
)


def _heal(cloud: FakeCloud, healthy: dict[str, Any]) -> None:
    cloud.login = healthy["login"]
    cloud.devices = healthy["devices"]
    cloud.failure = None


@pytest.fixture
def healthy(cloud: FakeCloud) -> dict[str, Any]:
    """What the cloud answers when nothing is wrong."""
    return {"login": cloud.login, "devices": cloud.devices}



async def test_user_creates_the_entry(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """The e-mail is stored as typed, trimmed, and identifies the entry lowercase."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "DeLonghi (Soul)"
    assert result["data"] == {
        CONF_EMAIL: EMAIL,
        CONF_PASSWORD: PASSWORD,
        CONF_REGION: "us",
    }
    assert result["result"].unique_id == EMAIL.lower()
    assert result["result"].state is ConfigEntryState.LOADED


@ERRORS
async def test_user_recovers_from_errors(
    hass: HomeAssistant,
    cloud: FakeCloud,
    healthy: dict[str, Any],
    arrange: Any,
    error: str,
) -> None:
    """After each failure the same form accepts a second attempt."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    arrange(cloud)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}

    _heal(cloud, healthy)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_aborts_for_a_known_account(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """The same account in another spelling is still the same account."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={**USER_INPUT, CONF_EMAIL: EMAIL.upper()},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert cloud.requests == []


async def test_reauth_stores_the_new_password(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Only the password changes, and the entry is loaded with it."""
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["email"] == EMAIL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert dict(entry.data) == {
        CONF_EMAIL: EMAIL,
        CONF_PASSWORD: "new",
        CONF_REGION: "eu",
    }
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("arrange", "error"),
    [
        (_refused, "invalid_auth"),
        (_rate_limited, "cannot_connect"),
        (_no_network, "cannot_connect"),
        (_surprise, "unknown"),
    ],
)
async def test_reauth_recovers_from_errors(
    hass: HomeAssistant,
    cloud: FakeCloud,
    healthy: dict[str, Any],
    entry: MockConfigEntry,
    arrange: Any,
    error: str,
) -> None:
    """A wrong password can simply be corrected."""
    result = await entry.start_reauth_flow(hass)
    arrange(cloud)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert entry.data[CONF_PASSWORD] == PASSWORD

    _heal(cloud, healthy)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"


async def test_reauth_accepts_a_password_while_no_machine_is_listed(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """The password is right; the missing machine is the setup's business."""
    result = await entry.start_reauth_flow(hass)
    _no_machine(cloud)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new"}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.SETUP_RETRY


@ERRORS
async def test_reconfigure_recovers_and_changes_region_and_password(
    hass: HomeAssistant,
    cloud: FakeCloud,
    healthy: dict[str, Any],
    entry: MockConfigEntry,
    arrange: Any,
    error: str,
) -> None:
    """The account stays the same, whatever else is entered."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    arrange(cloud)
    user_input = {CONF_PASSWORD: "new", CONF_REGION: "us"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert entry.data[CONF_REGION] == "eu"

    _heal(cloud, healthy)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.data) == {CONF_EMAIL: EMAIL, **user_input}
    assert entry.unique_id == EMAIL.lower()


async def test_a_refused_password_at_startup_leads_to_reauth(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Retrying a wrong password for ever helps nobody."""
    _refused(cloud)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_confirm"


async def test_the_flow_logs_no_credentials(
    hass: HomeAssistant, cloud: FakeCloud, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither a success nor a surprise may put the login into the log."""
    with patch.object(cloud, "failure", RuntimeError("surprise")):
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}, data=USER_INPUT
        )
    assert "Unexpected error during auth" in caplog.text
    assert PASSWORD not in caplog.text
