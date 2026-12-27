"""Power state for the on/off switch, kept free of Home Assistant imports.

The switch has two sources of truth that disagree for minutes at a time:

- what the machine last *published* (Machine Status). On the Eletta Explore
  that is slow: a status change can take several minutes to show up, and a
  cloud-session connect before a command can itself take minutes;
- what the user last *asked for*.

Showing only the published status makes the toggle snap back to "off" right
after it was switched on, and stay there until the machine reports in.
Showing only the request would be a lie when a command is lost. So the switch
shows the request while it is in flight and for a bounded hold after it was
sent, and the published status as soon as it agrees - or once the hold has
run out, whichever comes first. A failed command clears the request at once.
"""

import math
from typing import Any

# Monitor states in which the machine is off, or on its way there.
POWER_OFF_STATUSES = frozenset({"standby", "going_to_sleep"})

# How long a sent command is shown before the published status takes over
# again. The Eletta was measured publishing its status only every 4-5 minutes
# while on, so anything shorter would flip the switch back while the machine
# is in fact warming up.
POWER_CONFIRM_HOLD = 420  # seconds


def reported_power(monitor: dict[str, Any] | None) -> bool | None:
    """On/off as published by the machine; None when there is no usable status."""
    if not monitor or "error" in monitor:
        return None
    name = monitor.get("status_name")
    if not isinstance(name, str) or not name or name == "unknown":
        return None
    return name not in POWER_OFF_STATUSES


class PowerIntent:
    """The last on/off request and how long it still outranks the machine."""

    def __init__(self) -> None:
        """Start without a request."""
        self.target: bool | None = None
        self._deadline = 0.0
        self._token = 0

    def start(self, target: bool) -> int:
        """A command was issued; returns a token identifying it."""
        self._token += 1
        self.target = target
        self._deadline = math.inf  # in flight: no hold runs yet
        return self._token

    def sent(self, token: int, now: float, hold: float = POWER_CONFIRM_HOLD) -> None:
        """The command reached the cloud; start the hold. Stale tokens are ignored."""
        if token == self._token and self.target is not None:
            self._deadline = now + hold

    def failed(self, token: int) -> None:
        """The command did not go out; forget it. Stale tokens are ignored."""
        if token == self._token:
            self.target = None
            self._deadline = 0.0

    @property
    def in_flight(self) -> bool:
        """Return whether a command is still on its way."""
        return self.target is not None and self._deadline == math.inf

    def resolve(self, reported: bool | None, now: float) -> bool | None:
        """The state to show, dropping the request once confirmed or expired."""
        if self.target is None:
            return reported
        if not self.in_flight and (reported == self.target or now >= self._deadline):
            self.target = None
            return reported
        return self.target
