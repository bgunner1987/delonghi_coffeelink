"""Fixtures: a De'Longhi cloud with two machines, answering on HTTP level.

Nothing of the integration is replaced, so every test runs through the real
login, polling and command code; only the network ends here.
"""

import base64
from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.delonghi_coffeelink.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_REGION,
    DOMAIN,
)
from homeassistant.core import HomeAssistant

EMAIL = "User@example.com"
PASSWORD = "secret"
SOUL = "AC000W000000001"
ELETTA = "AC000W000000002"

# A frame the official app sent to an Eletta; the last four bytes are the
# signature of that machine.
COFFEE_FRAME = "DQ+D8AIDAQBuAgMnAQa/qWp4qtoAxYYh"
SIGNATURE_APP_ID = 12944929

SOUL_STANDBY = "0BJ1DwRAAgUAAAJkAAAAAACSz2p8UbM="
_FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def monitor_blob(status: int, switches: int = 0, alarms: int = 0) -> str:
    """A monitor packet as an Eletta publishes it."""
    contents = bytes(
        [
            0x01,
            switches & 0xFF,
            switches >> 8,
            alarms & 0xFF,
            (alarms >> 8) & 0xFF,
            status,
            0x00,
            42,
            (alarms >> 16) & 0xFF,
            alarms >> 24,
            0x00,
            0x00,
            0x00,
        ]
    )
    data = bytes([0x75, 0x00]) + contents
    body = bytes([0x0D, len(data) + 3]) + data
    crc = 0x1D0F
    for byte in body:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return base64.b64encode(body + crc.to_bytes(2, "big") + bytes(4)).decode()


def _soul_properties() -> dict[str, dict[str, Any]]:
    properties = json.loads((_FIXTURES / "soul_properties.json").read_text())
    return properties | {
        "data_request": {"value": None},
        "data_response": {"value": None},
        "device_connected": {"value": "1"},
        "d302_monitor": {"value": SOUL_STANDBY},
        "d700_tot_bev_b": {"value": 4638},
        "software_version": {"value": "Millcore_demo 2.0.0"},
    }


def _eletta_properties() -> dict[str, dict[str, Any]]:
    return {
        "app_data_request": {"value": "DQ2D8A==", "data_updated_at": "t0"},
        "app_data_response": {"value": "DQ2D8A==", "data_updated_at": "t0"},
        "app_device_connected": {"value": "1"},
        "app_id": {"value": "0"},
        "d302_monitor_machine": {"value": monitor_blob(7)},
        "d270_serialnumber": {"value": "SERIAL-OF-THE-OWNER"},
        "software_version": {"value": "Striker 1.0"},
    }


class FakeCloud:
    """The Gigya login and the Ayla API of one account."""

    def __init__(self, aioclient_mock: AiohttpClientMocker) -> None:
        self.login: dict[str, Any] = {
            "errorCode": 0,
            "sessionInfo": {"sessionToken": "st", "sessionSecret": "c2VjcmV0"},
        }
        self.devices: list[dict[str, Any]] = [
            {
                "dsn": SOUL,
                "product_name": "Soul",
                "oem_model": "DL-millcore",
                "model": "AY008ESP1",
                "sw_version": "ADA 1.5.3",
                "lan_ip": "192.0.2.1",
                "connection_status": "Online",
                "connected_at": "2026-08-12T04:01:46Z",
            }
        ]
        self.properties = {SOUL: _soul_properties(), ELETTA: _eletta_properties()}
        self.writes: list[tuple[str, str, str]] = []
        # Set to answer every Ayla call with an exception or an HTTP status.
        self.failure: Exception | int | None = None
        self.write_failure: Exception | int | None = None
        self.logins = 0
        self.requests: list[str] = []
        for method in ("get", "post"):
            getattr(aioclient_mock, method)(re.compile(".*"), side_effect=self._answer)

    def add_eletta(self) -> None:
        """Put a second machine of another model on the account."""
        self.devices.append(
            {
                "dsn": ELETTA,
                "product_name": "Eletta",
                "oem_model": "DL-striker-cb",
                "connection_status": "Online",
            }
        )

    async def _answer(self, method: str, url: Any, data: Any) -> Any:
        path = str(url)
        self.requests.append(f"{method.upper()} {url.path}")

        def respond(body: Any, status: int = 200) -> AiohttpClientMockResponse:
            return AiohttpClientMockResponse(method, url, status=status, json=body)

        if isinstance(self.failure, Exception):
            raise self.failure
        if path.endswith("accounts.login"):
            self.logins += 1
            return respond(self.login)
        if path.endswith("accounts.getJWT"):
            return respond({"errorCode": 0, "id_token": "jwt"})
        if path.endswith("token_sign_in"):
            return respond({"access_token": "token", "expires_in": 3600})
        if self.failure is not None:
            return respond({}, self.failure)
        if path.endswith("devices.json"):
            return respond([{"device": device} for device in self.devices])
        dsn, _, rest = path.partition("/dsns/")[2].partition("/")
        if rest == "properties.json":
            return respond(
                [
                    {"property": {"name": name, **prop}}
                    for name, prop in self.properties[dsn].items()
                ]
            )
        name = rest.removeprefix("properties/").partition("/")[0].partition(".")[0]
        if method.lower() == "get":
            return respond({"property": self.properties[dsn][name]})
        if isinstance(self.write_failure, Exception):
            raise self.write_failure
        if self.write_failure is not None:
            return respond({}, self.write_failure)
        value = data["datapoint"]["value"]
        self.writes.append((dsn, name, value))
        if name == "app_device_connected":
            # What the machine does with a session: it takes over the app id.
            app_id = int.from_bytes(base64.b64decode(value)[4:], "big", signed=True)
            self.properties[dsn]["app_id"]["value"] = str(app_id)
        return respond({"datapoint": {}}, 201)

    def commands(self, dsn: str) -> list[str]:
        """The commands a machine got, without the session keepalives."""
        return [
            value
            for target, name, value in self.writes
            if target == dsn and name in ("data_request", "app_data_request")
        ]


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant find the integration in this repository."""


@pytest.fixture(autouse=True)
def _no_waiting() -> Any:
    """The pauses of the session handshake and of the HTTP retries."""
    package = "custom_components.delonghi_coffeelink"
    with (
        patch(f"{package}.coordinator.CONNECT_SETTLE_DELAY", 0),
        patch(f"{package}.ayla_client.CLOUD_HTTP_RETRY_BACKOFF", 0),
    ):
        yield


@pytest.fixture
def cloud(aioclient_mock: AiohttpClientMocker) -> FakeCloud:
    """The De'Longhi cloud with one PrimaDonna Soul."""
    return FakeCloud(aioclient_mock)


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry as this and every earlier version stores it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="DeLonghi (Soul)",
        unique_id=EMAIL.lower(),
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD, CONF_REGION: "eu"},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def learned(hass_storage: dict[str, Any]) -> None:
    """The Eletta has been used with the official app once."""
    hass_storage[f"{DOMAIN}_recipes_{ELETTA}"] = {
        "version": 1,
        "key": f"{DOMAIN}_recipes_{ELETTA}",
        "data": {"start": {"2": COFFEE_FRAME}, "stop": {}, "wake": None},
    }


@pytest.fixture
def setup(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> Callable[[], Awaitable[MockConfigEntry]]:
    """Set the account up, after the test has arranged the cloud."""

    async def _setup() -> MockConfigEntry:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _setup
