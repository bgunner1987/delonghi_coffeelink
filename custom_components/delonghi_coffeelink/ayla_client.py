"""Authentication and API client for DeLonghi Coffee Link via Ayla cloud.

Auth chain: Gigya email/password login -> Gigya JWT (HMAC-SHA1 signed request)
 -> Ayla SSO sign-in -> Ayla access_token.
"""

import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
import re
import time
from typing import Any
import urllib.parse

import aiohttp

from .const import (
    APP_ID_PROPERTY,
    AYLA_REGIONS,
    CLOUD_HTTP_RETRY_BACKOFF,
    CLOUD_HTTP_RETRY_COUNT,
    CLOUD_HTTP_TIMEOUT,
    CLOUD_LOGIN_PAUSE,
    CLOUD_TRANSIENT_HTTP_CODES,
    DEFAULT_REGION,
    GIGYA_API_KEY,
    GIGYA_BASE_URL,
)

_LOGGER = logging.getLogger(__name__)


def mask_dsn(text: str) -> str:
    """Shorten the serial numbers in a text for the log.

    Logs get pasted into public issues. The last four characters are enough to
    tell the machines of one account apart.
    """
    return re.sub(r"\bAC\w+(?=\w{4}\b)", "...", text)


class AuthError(Exception):
    """Raised when authentication fails."""


class InvalidCredentialsError(AuthError):
    """Raised when the account itself is refused, so only the user can fix it."""


class CloudError(Exception):
    """Raised for Ayla API errors."""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        """Keep the HTTP status with the message."""
        super().__init__(message)
        self.http_status = http_status


@dataclass
class AylaDevice:
    """Minimal device info."""

    dsn: str
    name: str
    oem_model: str
    model: str
    sw_version: str
    lan_ip: str
    connection_status: str
    # ISO-8601 timestamp at which the machine ESTABLISHED its current (or last)
    # connection to the Ayla cloud - read next to connection_status, not as a
    # last-heard-from: a machine online for months shows a months-old value.
    # Still the only honest source: the device_connected datapoint is an
    # application-level ping that goes stale while the machine keeps talking
    # (and, on cloud-session models, is written by this integration itself).
    connected_at: str = ""
    properties: dict[str, Any] = field(default_factory=dict)


# Gigya codes that mean the login data is refused: account disabled, wrong e-mail
# or password, unknown account, password change required. Everything else (rate
# limit, server fault, ...) may heal by itself and must not ask for a new password.
_GIGYA_CREDENTIAL_ERRORS = frozenset({403041, 403042, 403047, 403100})

_TIMEOUT = aiohttp.ClientTimeout(total=CLOUD_HTTP_TIMEOUT)


class DelonghiAylaClient:
    """Client for Gigya + Ayla flow."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        region: str = DEFAULT_REGION,
    ) -> None:
        """Prepare the client; nothing is sent yet."""
        if region not in AYLA_REGIONS:
            raise ValueError(f"Unknown Ayla region: {region!r}")
        self._session = session
        self._email = email
        self._password = password
        self._region = AYLA_REGIONS[region]
        self._access_token: str | None = None
        self._expires_at: float = 0
        self._login_lock = asyncio.Lock()
        self._logged_in_at: float | None = None
        # What the last login ended with if it must not be tried again yet.
        self._login_error: AuthError | CloudError | None = None
        self._login_not_before: float = 0

    @property
    def ads_url(self) -> str:
        """Return the device API base URL of the region."""
        return self._region["ads_url"]

    async def async_authenticate(self) -> None:
        """Perform full auth chain: Gigya -> JWT -> Ayla SSO."""
        jwt = await self._gigya_login_and_jwt()
        await self._ayla_sso_sign_in(jwt)

    async def async_ensure_auth(self) -> None:
        """Log in when there is no valid token: one at a time, and not in a loop."""
        async with self._login_lock:
            if self._access_token and time.time() <= self._expires_at - 30:
                return
            if self._login_error and time.monotonic() < self._login_not_before:
                raise type(self._login_error)(str(self._login_error))
            self._login_error = None
            try:
                await self.async_authenticate()
            except AuthError as err:
                self._pause_logins(err, time.monotonic())
                raise

    def _pause_logins(self, error: AuthError | CloudError, since: float) -> None:
        """Answer with this error until the cloud may be asked again."""
        self._login_error = error
        self._login_not_before = since + CLOUD_LOGIN_PAUSE

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"auth_token {self._access_token}"}

    def _drop_refused_token(self, status: int, headers: dict[str, str]) -> None:
        """Log in again before the next call when the cloud refuses our token.

        A token revoked before its expiry would otherwise be used until then. If
        the token is fresh, another one will not help either, so that waits.
        """
        if status != 401 or headers != self._auth_headers():
            return  # not refused, or another call has already got a new one
        self._access_token = None
        if self._logged_in_at is not None:
            self._pause_logins(
                CloudError("The cloud refuses a fresh login", http_status=status),
                self._logged_in_at,
            )

    @staticmethod
    def _value_hint(value: Any) -> str:
        if isinstance(value, str):
            return f"len={len(value)}"
        return type(value).__name__

    def _log_http(
        self,
        method: str,
        url: str,
        status: int,
        elapsed_ms: float,
        *,
        detail: str = "",
    ) -> None:
        msg = "%s %s -> HTTP %d (%.0fms)%s"
        args: tuple[Any, ...] = (method, mask_dsn(url), status, elapsed_ms, detail)
        _LOGGER.debug(msg, *args)

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        ok_status: frozenset[int] | set[int] | None = None,
        op: str = "",
    ) -> Any:
        """HTTP request with transient retry.

        Every Ayla call should come through here. It reads the body as text
        *before* parsing, so a gateway error carrying a ``text/plain`` body
        cannot blow up in ``resp.json()`` - which is precisely how 504s escaped
        as an unretryable ``aiohttp.ContentTypeError`` while
        ``async_get_properties`` / ``async_get_devices`` bypassed this helper.
        """
        await self.async_ensure_auth()
        if ok_status is None:
            ok_status = frozenset({200, 201})
        operation = op or url.rsplit("/", 1)[-1]
        last_error: CloudError | None = None
        for attempt in range(CLOUD_HTTP_RETRY_COUNT + 1):
            started = time.monotonic()
            headers = self._auth_headers()
            try:
                async with self._session.request(
                    method,
                    url,
                    timeout=_TIMEOUT,
                    headers=headers,
                    json=json_body,
                    data=data,
                ) as resp:
                    elapsed_ms = (time.monotonic() - started) * 1000
                    text = await resp.text()
                    detail = f" [{op}]" if op else ""
                    if json_body and "datapoint" in json_body:
                        prop_val = json_body["datapoint"].get("value")
                        detail += f" value={self._value_hint(prop_val)}"
                    self._log_http(method, url, resp.status, elapsed_ms, detail=detail)

                    if (
                        resp.status in CLOUD_TRANSIENT_HTTP_CODES
                        and attempt < CLOUD_HTTP_RETRY_COUNT
                    ):
                        _LOGGER.debug(
                            "Ayla transient HTTP %d on %s %s; retry %d/%d in %.1fs",
                            resp.status,
                            method,
                            operation,
                            attempt + 1,
                            CLOUD_HTTP_RETRY_COUNT,
                            CLOUD_HTTP_RETRY_BACKOFF * (attempt + 1),
                        )
                        await asyncio.sleep(CLOUD_HTTP_RETRY_BACKOFF * (attempt + 1))
                        continue

                    if resp.status not in ok_status:
                        self._drop_refused_token(resp.status, headers)
                        raise CloudError(
                            f"{op or method} failed (HTTP {resp.status}): "
                            f"{mask_dsn(text[:300])}",
                            http_status=resp.status,
                        )

                    if not text.strip():
                        result = None
                    else:
                        try:
                            result = json.loads(text)
                        except json.JSONDecodeError as err:
                            raise CloudError(
                                f"{op or method}: expected JSON, "
                                f"got {resp.content_type!r}: {text[:200]}",
                                http_status=resp.status,
                            ) from err
                    if attempt:
                        _LOGGER.debug(
                            "Ayla %s %s succeeded after %d retr%s",
                            method,
                            operation,
                            attempt,
                            "y" if attempt == 1 else "ies",
                        )
                    return result
            # TimeoutError is NOT an aiohttp.ClientError (ServerTimeoutError is,
            # but that only covers the connect phase), so without it here a total
            # timeout would escape raw - unretried, and past every caller that
            # was built to expect CloudError.
            except (aiohttp.ClientError, TimeoutError) as err:
                elapsed_ms = (time.monotonic() - started) * 1000
                error_kind = (
                    "timeout" if isinstance(err, TimeoutError) else "network error"
                )
                error_detail = f": {err}" if str(err) else ""
                last_error = CloudError(
                    f"{op or method} {error_kind} after {elapsed_ms:.0f}ms"
                    f"{error_detail}"
                )
                if attempt < CLOUD_HTTP_RETRY_COUNT:
                    _LOGGER.debug(
                        "Ayla %s on %s %s; retry %d/%d%s",
                        error_kind,
                        method,
                        operation,
                        attempt + 1,
                        CLOUD_HTTP_RETRY_COUNT,
                        error_detail,
                    )
                    await asyncio.sleep(CLOUD_HTTP_RETRY_BACKOFF * (attempt + 1))
                    continue
                raise last_error from err

        raise last_error or CloudError(f"{op or method} failed after retries")

    async def _post(
        self, url: str, op: str, headers: dict[str, str] | None = None, **body: Any
    ) -> tuple[int, str]:
        """POST once, never retried; a network failure becomes a CloudError.

        Without that, no internet at startup ended in an unexpected error that
        Home Assistant does not retry, and a lost command in a raw traceback.
        """
        try:
            async with self._session.post(
                url, headers=headers, timeout=_TIMEOUT, **body
            ) as resp:
                return resp.status, await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            kind = "timeout" if isinstance(err, TimeoutError) else "network error"
            raise CloudError(f"{op}: {kind} {err}".rstrip()) from err

    @staticmethod
    def _login_answer(text: str, op: str) -> dict[str, Any]:
        """Parse one answer of the login chain; it is always a JSON object."""
        try:
            body = json.loads(text)
        except json.JSONDecodeError as err:
            raise CloudError(f"{op}: expected JSON, got {text[:200]}") from err
        if not isinstance(body, dict):
            raise CloudError(f"{op}: expected an object, got {type(body).__name__}")
        return body

    async def _gigya_login_and_jwt(self) -> str:
        """Login to Gigya + get JWT via signed request (HMAC-SHA1 with sessionSecret)."""
        login_url = f"{GIGYA_BASE_URL}/accounts.login"
        _, text = await self._post(
            login_url,
            "Gigya login",
            data={
                "apiKey": GIGYA_API_KEY,
                "loginID": self._email,
                "password": self._password,
                "format": "json",
                "targetEnv": "mobile",
            },
        )
        body = self._login_answer(text, "Gigya login")
        code = body.get("errorCode")
        if code != 0:
            message = f"Gigya login failed: {body.get('errorMessage')} (code {code})"
            if code in _GIGYA_CREDENTIAL_ERRORS:
                raise InvalidCredentialsError(message)
            if isinstance(code, int) and code >= 500000:
                raise CloudError(message)
            raise AuthError(message)

        try:
            session_token = body["sessionInfo"]["sessionToken"]
            session_secret = base64.b64decode(body["sessionInfo"]["sessionSecret"])
        except (KeyError, TypeError, ValueError) as err:
            raise CloudError("Gigya login: no usable session in the answer") from err

        timestamp = str(int(time.time()))
        nonce = f"{timestamp}_1"
        url = f"{GIGYA_BASE_URL}/accounts.getJWT"
        params = {
            "apiKey": GIGYA_API_KEY,
            "oauth_token": session_token,
            "format": "json",
            "timestamp": timestamp,
            "nonce": nonce,
        }
        sorted_params = "&".join(
            f"{k}={urllib.parse.quote(str(v), safe='')}"
            for k, v in sorted(params.items())
        )
        base_str = f"POST&{urllib.parse.quote(url, safe='')}&{urllib.parse.quote(sorted_params, safe='')}"
        sig = base64.b64encode(
            hmac.new(session_secret, base_str.encode(), hashlib.sha1).digest()
        ).decode()
        params["sig"] = sig
        _, text = await self._post(url, "Gigya getJWT", data=params)
        jwt_body = self._login_answer(text, "Gigya getJWT")
        if jwt_body.get("errorCode") != 0:
            raise AuthError(f"Gigya getJWT failed: {jwt_body.get('errorMessage')}")
        if not isinstance(token := jwt_body.get("id_token"), str):
            raise CloudError("Gigya getJWT: no id_token in the answer")
        return token

    async def _ayla_sso_sign_in(self, jwt_token: str) -> None:
        """Exchange JWT for Ayla access_token (form-urlencoded)."""
        url = f"{self._region['user_url']}/api/v1/token_sign_in"
        data = {
            "token": jwt_token,
            "app_id": self._region["app_id"],
            "app_secret": self._region["app_secret"],
        }
        status, text = await self._post(url, "Ayla SSO", data=data)
        if status >= 500:
            raise CloudError(f"Ayla SSO failed (HTTP {status})", http_status=status)
        if status not in (200, 201):
            raise AuthError(f"Ayla SSO failed (HTTP {status}): {text[:300]}")
        body = self._login_answer(text, "Ayla SSO")
        if "access_token" not in body:
            # Names only: the answer may carry other tokens.
            raise AuthError(f"Ayla SSO: no access_token among {sorted(body)}")
        self._access_token = body["access_token"]
        self._logged_in_at = time.monotonic()
        self._expires_at = time.time() + body.get("expires_in", 3600)

    async def async_get_devices(self) -> list[AylaDevice]:
        """List all Ayla devices tied to this account."""
        url = f"{self.ads_url}/apiv1/devices.json"
        data = await self._request_json(
            "GET",
            url,
            ok_status=frozenset({200}),
            op="get devices",
        )
        if not isinstance(data, list):
            raise CloudError(f"get devices: expected a list, got {type(data).__name__}")

        devices: list[AylaDevice] = []
        for index, wrap in enumerate(data):
            if not isinstance(wrap, dict):
                raise CloudError(f"get devices: item {index} is not an object")
            d = wrap.get("device", wrap)
            if not isinstance(d, dict):
                raise CloudError(f"get devices: item {index} has invalid device data")
            devices.append(
                AylaDevice(
                    dsn=d.get("dsn", ""),
                    name=d.get("product_name") or d.get("dsn", ""),
                    oem_model=d.get("oem_model", ""),
                    model=d.get("model", ""),
                    sw_version=d.get("sw_version", ""),
                    lan_ip=d.get("lan_ip", ""),
                    connection_status=d.get("connection_status", "Unknown"),
                    connected_at=d.get("connected_at") or "",
                )
            )
        return devices

    async def async_get_properties(self, dsn: str) -> dict[str, Any]:
        """Fetch all properties of a device, keyed by property name."""
        url = f"{self.ads_url}/apiv1/dsns/{dsn}/properties.json"
        data = await self._request_json(
            "GET",
            url,
            ok_status=frozenset({200}),
            op="get properties",
        )
        if not isinstance(data, list):
            raise CloudError(
                f"get properties: expected a list, got {type(data).__name__}"
            )

        props: dict[str, Any] = {}
        for index, item in enumerate(data):
            if not isinstance(item, dict):
                raise CloudError(f"get properties: item {index} is not an object")
            p = item.get("property", {})
            if not isinstance(p, dict):
                raise CloudError(
                    f"get properties: item {index} has invalid property data"
                )
            name = p.get("name")
            if name:
                if not isinstance(name, str):
                    raise CloudError(f"get properties: item {index} has invalid name")
                props[name] = p
        return props

    async def async_set_property_value(
        self, dsn: str, property_name: str, value: Any
    ) -> None:
        """Write a value to a device property (e.g. data_request), exactly once.

        Not retried on purpose: a lost answer does not mean a lost command, and
        a second write could brew a second cup.
        """
        await self.async_ensure_auth()
        headers = self._auth_headers()
        url = f"{self.ads_url}/apiv1/dsns/{dsn}/properties/{property_name}/datapoints.json"
        status, text = await self._post(
            url,
            f"set_property {property_name}",
            headers=headers,
            json={"datapoint": {"value": value}},
        )
        if status not in (200, 201):
            self._drop_refused_token(status, headers)
            raise CloudError(
                f"set_property {property_name} failed (HTTP {status}): "
                f"{mask_dsn(text[:300])}",
                http_status=status,
            )

    async def async_get_property_resilient(
        self, dsn: str, property_name: str
    ) -> dict[str, Any]:
        """Eletta-only: GET with retry (confirm loop live app_id polling)."""
        url = f"{self.ads_url}/apiv1/dsns/{dsn}/properties/{property_name}.json"
        data = await self._request_json(
            "GET",
            url,
            ok_status=frozenset({200}),
            op=f"get {property_name}",
        )
        prop = data.get("property") if isinstance(data, dict) else None
        if not isinstance(prop, dict):
            raise CloudError(
                f"get_property {property_name}: unexpected response, "
                f"got {type(prop).__name__}"
            )
        raw = prop.get("value")
        _LOGGER.debug(
            "Property %s dsn=%s value=%s",
            property_name,
            mask_dsn(dsn),
            raw if property_name == APP_ID_PROPERTY else self._value_hint(raw),
        )
        return prop

    async def async_post_cloud_session(
        self, dsn: str, connected_property: str, integration_app_id: int
    ) -> None:
        """Register a cloud app session (app_device_connected / device_connected).

        Payload: base64(timestamp_4bytes + signed_app_id_4bytes), per DlghIoT.
        """
        now_s = int(time.time())
        payload = base64.b64encode(
            now_s.to_bytes(4, "big", signed=False)
            + integration_app_id_to_bytes(integration_app_id)
        ).decode("utf-8")
        _LOGGER.info(
            "POST cloud session connect dsn=%s property=%s app_id=%d (0x%08x) payload_len=%d",
            mask_dsn(dsn),
            connected_property,
            integration_app_id,
            integration_app_id & 0xFFFFFFFF,
            len(payload),
        )
        url = (
            f"{self.ads_url}/apiv1/dsns/{dsn}/properties/"
            f"{connected_property}/datapoints.json"
        )
        await self._request_json(
            "POST",
            url,
            json_body={"datapoint": {"value": payload}},
            ok_status=frozenset({200, 201}),
            op=f"set {connected_property}",
        )


def normalize_signed_app_id(app_id: int) -> int:
    """Convert an app id to signed int32 (matches machine property decimal form)."""
    return ((app_id & 0xFFFFFFFF) ^ 0x80000000) - 0x80000000


def integration_app_id_to_bytes(app_id: int) -> bytes:
    """Encode app id as signed int32 big-endian (DlghIoT convention)."""
    return normalize_signed_app_id(app_id).to_bytes(4, "big", signed=True)
