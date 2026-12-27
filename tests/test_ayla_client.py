"""Tests for the shared Ayla HTTP request path."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import sys
import time
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

PKG_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "delonghi_coffeelink"
)
PKG_NAME = "delonghi_ayla_tests"

package = types.ModuleType(PKG_NAME)
package.__path__ = [str(PKG_DIR)]
sys.modules[PKG_NAME] = package


def _load(name: str):
    full_name = f"{PKG_NAME}.{name}"
    spec = importlib.util.spec_from_file_location(full_name, PKG_DIR / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


const = _load("const")
ayla_client = _load("ayla_client")


class _FakeResponse:
    """Minimal aiohttp response context manager used by _request_json."""

    def __init__(
        self,
        status: int,
        body: object,
        *,
        content_type: str = "application/json",
    ) -> None:
        self.status = status
        self.content_type = content_type
        self._text = body if isinstance(body, str) else json.dumps(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    async def text(self) -> str:
        return self._text


class _FakeSession:
    """Return queued responses or raise queued network errors."""

    def __init__(self, *outcomes: object) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)


def _authenticated_client(session):
    client = ayla_client.DelonghiAylaClient(session, "user@example.com", "secret")
    client._access_token = "token"
    client._expires_at = time.time() + 3600
    return client


def test_get_devices_uses_request_json_and_maps_response() -> None:
    session = _FakeSession(
        _FakeResponse(
            200,
            [
                {
                    "device": {
                        "dsn": "dsn-1",
                        "product_name": "Kitchen machine",
                        "oem_model": "oem",
                        "model": "model",
                        "sw_version": "1.2.3",
                        "lan_ip": "192.0.2.1",
                        "connection_status": "Online",
                        "connected_at": "2026-08-27T08:30:00Z",
                    }
                },
                {"dsn": "dsn-2"},
            ],
        )
    )
    client = _authenticated_client(session)

    devices = asyncio.run(client.async_get_devices())

    assert [(method, url) for method, url, _kwargs in session.calls] == [
        ("GET", f"{const.AYLA_REGIONS[const.REGION_EU]['ads_url']}/apiv1/devices.json")
    ]
    assert devices == [
        ayla_client.AylaDevice(
            dsn="dsn-1",
            name="Kitchen machine",
            oem_model="oem",
            model="model",
            sw_version="1.2.3",
            lan_ip="192.0.2.1",
            connection_status="Online",
            connected_at="2026-08-27T08:30:00Z",
        ),
        ayla_client.AylaDevice(
            dsn="dsn-2",
            name="dsn-2",
            oem_model="",
            model="",
            sw_version="",
            lan_ip="",
            connection_status="Unknown",
        ),
    ]


def test_get_properties_uses_request_json_and_indexes_by_name() -> None:
    temperature = {"name": "temperature", "value": 92}
    session = _FakeSession(
        _FakeResponse(
            200,
            [
                {"property": temperature},
                {"property": {"value": "missing name"}},
                {},
            ],
        )
    )
    client = _authenticated_client(session)

    properties = asyncio.run(client.async_get_properties("dsn-1"))

    assert [(method, url) for method, url, _kwargs in session.calls] == [
        (
            "GET",
            f"{const.AYLA_REGIONS[const.REGION_EU]['ads_url']}/apiv1/dsns/dsn-1/properties.json",
        )
    ]
    assert properties == {"temperature": temperature}


@pytest.mark.parametrize(
    ("method_name", "args", "success_body"),
    [
        ("async_get_devices", (), []),
        ("async_get_properties", ("dsn-1",), []),
    ],
)
def test_read_methods_retry_transient_error(
    method_name: str, args: tuple[str, ...], success_body: object
) -> None:
    session = _FakeSession(
        _FakeResponse(504, "Gateway Time-out", content_type="text/plain"),
        _FakeResponse(200, success_body),
    )
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with patch.object(ayla_client.asyncio, "sleep", sleep):
        result = asyncio.run(getattr(client, method_name)(*args))

    assert result == ([] if method_name == "async_get_devices" else {})
    assert len(session.calls) == 2
    sleep.assert_awaited_once_with(const.CLOUD_HTTP_RETRY_BACKOFF)


@pytest.mark.parametrize("status", sorted(const.CLOUD_TRANSIENT_HTTP_CODES))
def test_request_json_retries_each_transient_status(status: int) -> None:
    session = _FakeSession(
        _FakeResponse(status, "temporary gateway failure", content_type="text/plain"),
        _FakeResponse(200, {"ok": True}),
    )
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with patch.object(ayla_client.asyncio, "sleep", sleep):
        result = asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    assert result == {"ok": True}
    assert len(session.calls) == 2
    sleep.assert_awaited_once_with(const.CLOUD_HTTP_RETRY_BACKOFF)


def test_get_devices_raises_after_504_retries_are_exhausted() -> None:
    session = _FakeSession(
        *[
            _FakeResponse(504, "Gateway Time-out", content_type="text/plain")
            for _ in range(const.CLOUD_HTTP_RETRY_COUNT + 1)
        ]
    )
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with (
        patch.object(ayla_client.asyncio, "sleep", sleep),
        pytest.raises(ayla_client.CloudError) as exc_info,
    ):
        asyncio.run(client.async_get_devices())

    assert exc_info.value.http_status == 504
    assert "Gateway Time-out" in str(exc_info.value)
    assert len(session.calls) == const.CLOUD_HTTP_RETRY_COUNT + 1
    assert [call.args[0] for call in sleep.await_args_list] == [
        const.CLOUD_HTTP_RETRY_BACKOFF,
        const.CLOUD_HTTP_RETRY_BACKOFF * 2,
    ]


def test_request_json_does_not_retry_non_transient_status() -> None:
    session = _FakeSession(_FakeResponse(404, {"error": "not found"}))
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with (
        patch.object(ayla_client.asyncio, "sleep", sleep),
        pytest.raises(ayla_client.CloudError) as exc_info,
    ):
        asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    assert exc_info.value.http_status == 404
    assert len(session.calls) == 1
    sleep.assert_not_awaited()


def test_request_json_retries_network_error() -> None:
    session = _FakeSession(
        aiohttp.ClientConnectionError("connection lost"),
        _FakeResponse(200, {"ok": True}),
    )
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with patch.object(ayla_client.asyncio, "sleep", sleep):
        result = asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    assert result == {"ok": True}
    assert len(session.calls) == 2
    sleep.assert_awaited_once_with(const.CLOUD_HTTP_RETRY_BACKOFF)


def test_request_json_retries_runtime_timeout() -> None:
    session = _FakeSession(
        TimeoutError("request timed out"),
        _FakeResponse(200, {"ok": True}),
    )
    client = _authenticated_client(session)
    sleep = AsyncMock()

    with patch.object(ayla_client.asyncio, "sleep", sleep):
        result = asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    assert result == {"ok": True}
    assert len(session.calls) == 2
    sleep.assert_awaited_once_with(const.CLOUD_HTTP_RETRY_BACKOFF)


def test_authentication_error_is_not_retried_or_normalized() -> None:
    session = MagicMock()
    client = _authenticated_client(session)
    client.async_ensure_auth = AsyncMock(
        side_effect=ayla_client.AuthError("invalid credentials")
    )
    sleep = AsyncMock()

    with (
        patch.object(ayla_client.asyncio, "sleep", sleep),
        pytest.raises(ayla_client.AuthError, match="invalid credentials"),
    ):
        asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    session.request.assert_not_called()
    sleep.assert_not_awaited()


def test_transient_retry_logging_stays_at_debug(caplog) -> None:
    session = _FakeSession(
        _FakeResponse(504, "Gateway Time-out", content_type="text/plain"),
        _FakeResponse(200, {"ok": True}),
    )
    client = _authenticated_client(session)

    with (
        caplog.at_level(logging.DEBUG, logger=ayla_client.__name__),
        patch.object(ayla_client.asyncio, "sleep", AsyncMock()),
    ):
        asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )

    assert any("retry 1/2" in record.getMessage() for record in caplog.records)
    assert any(
        "succeeded after 1 retry" in record.getMessage() for record in caplog.records
    )
    assert not any(record.levelno >= logging.WARNING for record in caplog.records)


def test_request_json_wraps_invalid_json() -> None:
    session = _FakeSession(_FakeResponse(200, "not json", content_type="text/plain"))
    client = _authenticated_client(session)

    with pytest.raises(ayla_client.CloudError, match="expected JSON"):
        asyncio.run(
            client._request_json("GET", "https://example.test/resource", op="test")
        )


@pytest.mark.parametrize(
    ("method_name", "args", "response"),
    [
        ("async_get_devices", (), None),
        ("async_get_devices", (), {}),
        ("async_get_devices", (), ["invalid"]),
        ("async_get_devices", (), [{"device": "invalid"}]),
        ("async_get_properties", ("dsn-1",), None),
        ("async_get_properties", ("dsn-1",), {}),
        ("async_get_properties", ("dsn-1",), ["invalid"]),
        ("async_get_properties", ("dsn-1",), [{"property": "invalid"}]),
        ("async_get_properties", ("dsn-1",), [{"property": {"name": 1}}]),
    ],
)
def test_read_methods_reject_invalid_response_shapes(
    method_name: str, args: tuple[str, ...], response: object
) -> None:
    client = _authenticated_client(MagicMock())
    client._request_json = AsyncMock(return_value=response)

    with pytest.raises(ayla_client.CloudError):
        asyncio.run(getattr(client, method_name)(*args))


# --- login chain and commands ------------------------------------------------

_LOGIN_OK = {
    "errorCode": 0,
    "sessionInfo": {"sessionToken": "st", "sessionSecret": "c2VjcmV0"},
}
_JWT_OK = {"errorCode": 0, "id_token": "jwt"}
_SSO_OK = {"access_token": "at", "expires_in": 3600}


def _login(*outcomes: object):
    session = _FakeSession(
        *(
            outcome
            if isinstance(outcome, (BaseException, _FakeResponse))
            else _FakeResponse(200, outcome)
            for outcome in outcomes
        )
    )
    client = ayla_client.DelonghiAylaClient(session, "user@example.com", "secret")
    asyncio.run(client.async_authenticate())
    return client, session


def test_login_walks_the_whole_chain() -> None:
    client, session = _login(_LOGIN_OK, _JWT_OK, _SSO_OK)
    assert client._access_token == "at"
    assert [url.rsplit("/", 1)[-1] for _, url, _ in session.calls] == [
        "accounts.login",
        "accounts.getJWT",
        "token_sign_in",
    ]
    assert session.calls[2][2]["data"]["token"] == "jwt"


@pytest.mark.parametrize("step", [0, 1, 2])
@pytest.mark.parametrize(
    "failure",
    [
        aiohttp.ClientConnectionError("no route"),
        TimeoutError(),
        _FakeResponse(200, "<html>Bad Gateway</html>", content_type="text/html"),
        _FakeResponse(200, ["unexpected"]),
    ],
    ids=["network", "timeout", "html", "list"],
)
def test_a_broken_login_step_is_a_cloud_error(step: int, failure: object) -> None:
    """These used to escape raw, so a start without internet was never retried."""
    outcomes: list[object] = [_LOGIN_OK, _JWT_OK, _SSO_OK]
    outcomes[step] = failure
    with pytest.raises(ayla_client.CloudError):
        _login(*outcomes)


@pytest.mark.parametrize(
    "outcomes",
    [
        ({"errorCode": 0},),
        ({"errorCode": 0, "sessionInfo": {"sessionToken": "t", "sessionSecret": "x"}},),
        (_LOGIN_OK, {"errorCode": 0}),
    ],
    ids=["no session", "secret is not base64", "no jwt"],
)
def test_an_incomplete_login_answer_is_a_cloud_error(outcomes: tuple) -> None:
    with pytest.raises(ayla_client.CloudError):
        _login(*outcomes)


@pytest.mark.parametrize("code", sorted(ayla_client._GIGYA_CREDENTIAL_ERRORS))
def test_only_refused_credentials_ask_for_a_new_password(code: int) -> None:
    with pytest.raises(ayla_client.InvalidCredentialsError):
        _login({"errorCode": code, "errorMessage": "Invalid LoginID"})


@pytest.mark.parametrize(
    "outcomes",
    [
        ({"errorCode": 403048, "errorMessage": "API rate limit exceeded"},),
        ({"errorCode": 500001, "errorMessage": "General Server Error"},),
        (_LOGIN_OK, {"errorCode": 403005, "errorMessage": "Unauthorized user"}),
        (_LOGIN_OK, _JWT_OK, _FakeResponse(503, "busy")),
    ],
)
def test_other_login_failures_are_not_blamed_on_the_password(outcomes: tuple) -> None:
    with pytest.raises((ayla_client.AuthError, ayla_client.CloudError)) as err:
        _login(*outcomes)
    assert not isinstance(err.value, ayla_client.InvalidCredentialsError)
    # A server fault is an outage: only a refusal pauses the next login.
    outage = "Server Error" in str(err.value) or "503" in str(err.value)
    assert isinstance(err.value, ayla_client.CloudError) is outage


def test_a_missing_access_token_does_not_put_the_other_tokens_in_the_log() -> None:
    with pytest.raises(ayla_client.AuthError) as err:
        _login(_LOGIN_OK, _JWT_OK, {"refresh_token": "do-not-log"})
    assert "refresh_token" in str(err.value)
    assert "do-not-log" not in str(err.value)


@pytest.mark.parametrize(
    "failure",
    [aiohttp.ServerDisconnectedError(), TimeoutError(), _FakeResponse(504, "late")],
)
def test_a_command_is_written_once_and_never_retried(failure: object) -> None:
    """The answer can be lost after the command arrived; twice is two coffees."""
    session = _FakeSession(failure)
    client = _authenticated_client(session)
    with pytest.raises(ayla_client.CloudError):
        asyncio.run(client.async_set_property_value("dsn-1", "data_request", "AA=="))
    assert len(session.calls) == 1


def test_a_command_goes_out_unchanged() -> None:
    session = _FakeSession(_FakeResponse(201, {"datapoint": {}}))
    client = _authenticated_client(session)
    asyncio.run(client.async_set_property_value("dsn-1", "data_request", "DQ2D8A=="))
    _method, url, kwargs = session.calls[0]
    assert url.endswith("/apiv1/dsns/dsn-1/properties/data_request/datapoints.json")
    assert kwargs["json"] == {"datapoint": {"value": "DQ2D8A=="}}
    assert kwargs["headers"] == {"Authorization": "auth_token token"}


def test_a_late_refusal_of_the_old_token_does_not_cost_the_new_one() -> None:
    """Another machine's call has logged in again while this one was on its way."""
    client = _authenticated_client(_FakeSession())
    client._logged_in_at = time.monotonic()
    old = client._auth_headers()
    client._access_token = "new"
    client._drop_refused_token(401, old)
    assert client._access_token == "new"
    asyncio.run(client.async_ensure_auth())


@pytest.mark.parametrize("call", ["read", "write"])
def test_a_refused_token_is_not_used_again(call: str) -> None:
    """A token revoked early used to be kept until its expiry, up to a day."""
    client = _authenticated_client(_FakeSession(_FakeResponse(401, "expired")))
    with pytest.raises(ayla_client.CloudError):
        if call == "read":
            asyncio.run(client.async_get_devices())
        else:
            asyncio.run(client.async_set_property_value("dsn-1", "data_request", "A"))
    assert client._access_token is None


def test_session_registration_carries_time_and_app_id() -> None:
    session = _FakeSession(_FakeResponse(201, {"datapoint": {}}))
    client = _authenticated_client(session)
    with patch.object(ayla_client.time, "time", return_value=1_700_000_000):
        client._expires_at = 1_700_003_600
        asyncio.run(client.async_post_cloud_session("dsn-1", "app_device_connected", -2))
    value = session.calls[0][2]["json"]["datapoint"]["value"]
    assert base64.b64decode(value).hex() == "6553f100fffffffe"


@pytest.mark.parametrize("answer", [{"other": 1}, None, []])
def test_a_property_answer_without_a_property_is_a_cloud_error(answer: object) -> None:
    client = _authenticated_client(_FakeSession(_FakeResponse(200, answer)))
    with pytest.raises(ayla_client.CloudError, match="unexpected response"):
        asyncio.run(client.async_get_property_resilient("dsn-1", "app_id"))


def test_an_empty_answer_is_no_data() -> None:
    client = _authenticated_client(_FakeSession(_FakeResponse(200, " ")))
    assert asyncio.run(client._request_json("GET", "https://example.test/x")) is None
