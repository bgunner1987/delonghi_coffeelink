"""Pure tests for the on/off switch state (power.py) - no Home Assistant needed.

The switch replaces an input_boolean plus two automations. What it must get
right is exactly where those automations went wrong on a slow-publishing
Eletta: it must not snap back to "off" while a wake is still on its way, must
not claim "on" forever when the wake was lost, and must forget a request that
never went out.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PKG_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "delonghi_coffeelink"
)

_spec = importlib.util.spec_from_file_location(
    "delonghi_power_under_test", PKG_DIR / "power.py"
)
assert _spec and _spec.loader
power = importlib.util.module_from_spec(_spec)
sys.modules["delonghi_power_under_test"] = power
_spec.loader.exec_module(power)

HOLD = power.POWER_CONFIRM_HOLD


@pytest.mark.parametrize(
    "monitor,expected",
    [
        ({"status": 0, "status_name": "standby"}, False),
        ({"status": 2, "status_name": "going_to_sleep"}, False),
        ({"status": 1, "status_name": "waking_up"}, True),
        ({"status": 7, "status_name": "ready"}, True),
        ({"status": 8, "status_name": "rinsing"}, True),
        ({"status": 11, "status_name": "dispensing_hot_water"}, True),
        ({"status": 29, "status_name": "unknown"}, None),
        ({"error": "CRC mismatch"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_reported_power_from_machine_status(monitor, expected):
    assert power.reported_power(monitor) is expected


def test_no_request_shows_the_machine():
    intent = power.PowerIntent()
    assert intent.resolve(False, 0) is False
    assert intent.resolve(True, 0) is True
    assert intent.resolve(None, 0) is None


def test_a_wake_in_flight_is_shown_however_long_the_connect_takes():
    intent = power.PowerIntent()
    intent.start(True)
    # Minutes of cloud-session handshake: no hold is running yet.
    assert intent.resolve(False, 10_000) is True
    assert intent.in_flight


def test_a_sent_wake_holds_until_the_machine_confirms():
    intent = power.PowerIntent()
    token = intent.start(True)
    intent.sent(token, now=100)

    # The machine has not published since: keep showing the request.
    assert intent.resolve(False, 100 + HOLD - 1) is True
    # It reports waking up: the request is done, the machine is the truth now.
    assert intent.resolve(True, 100 + HOLD - 1) is True
    assert intent.target is None
    # ...and a later standby (auto-off) is shown straight away.
    assert intent.resolve(False, 100 + HOLD) is False


def test_a_lost_wake_stops_being_claimed_after_the_hold():
    intent = power.PowerIntent()
    token = intent.start(True)
    intent.sent(token, now=100)

    assert intent.resolve(False, 100 + HOLD) is False
    assert intent.target is None


def test_a_failed_command_is_forgotten_at_once():
    intent = power.PowerIntent()
    token = intent.start(True)
    intent.failed(token)

    assert intent.resolve(False, 0) is False


def test_only_the_latest_request_counts():
    """On, then off before the wake's connect finished: off wins."""
    intent = power.PowerIntent()
    first = intent.start(True)
    second = intent.start(False)

    intent.sent(first, now=100)  # the wake landing must not start a hold
    assert intent.in_flight
    intent.failed(first)  # nor may its failure wipe the newer request
    assert intent.resolve(True, 100) is False

    intent.sent(second, now=200)
    assert intent.resolve(True, 200 + HOLD - 1) is False
    assert intent.resolve(False, 200 + HOLD - 1) is False
    assert intent.target is None


def test_the_hold_covers_one_eletta_publish_cycle():
    # Measured: the Eletta publishes every 4-5 minutes while on.
    assert HOLD > 5 * 60
