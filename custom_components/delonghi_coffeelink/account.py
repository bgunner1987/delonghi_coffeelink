"""One De'Longhi account at runtime: its cloud client and its machines.

Every poll already lists all machines of the account, so machines that are added
to or removed from it are noticed here without a single extra request.
"""

from collections.abc import Callable
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .ayla_client import AylaDevice, DelonghiAylaClient
from .const import DOMAIN, MACHINE_REMOVAL_DELAY
from .coordinator import DelonghiCoordinator

_LOGGER = logging.getLogger(__name__)

type DelonghiConfigEntry = ConfigEntry[DelonghiAccount]


def machine_dsns(device: dr.AnyDeviceEntry) -> set[str]:
    """The DSNs a device-registry entry carries for this integration."""
    return {ident for domain, ident in device.identifiers if domain == DOMAIN}


class DelonghiAccount:
    """Runtime data of one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DelonghiConfigEntry,
        client: DelonghiAylaClient,
    ) -> None:
        """Start without machines; the setup adds the ones the account lists."""
        self.client = client
        self.coordinators: list[DelonghiCoordinator] = []
        self._hass = hass
        self._entry = entry
        self._listed: set[str] = set()
        self._missing_since: dict[str, float] = {}
        # Machines that appeared at runtime and have not answered a poll yet.
        self._pending: dict[str, DelonghiCoordinator] = {}
        self._joining: set[str] = set()
        self._machine_callbacks: list[Callable[[DelonghiCoordinator], None]] = []

    @callback
    def async_for_each_machine(
        self, add_machine: Callable[[DelonghiCoordinator], None]
    ) -> None:
        """Call add_machine for every machine, now and for each one added later."""
        self._machine_callbacks.append(add_machine)
        for coord in self.coordinators:
            add_machine(coord)

    @callback
    def async_is_listed(self, dsn: str) -> bool:
        """Whether the account listed this machine the last time it was asked."""
        return dsn in self._listed

    @callback
    def async_machines_listed(self, devices: list[AylaDevice]) -> None:
        """Compare the account's machine list with what is set up here."""
        self._listed = {device.dsn for device in devices}
        # An empty list is what a cloud hiccup or the wrong region looks like,
        # so it is never taken as "every machine is gone".
        if not self._listed:
            return
        self._remove_gone_machines()
        known = {coord.device.dsn for coord in self.coordinators}
        for device in devices:
            if device.dsn and device.dsn not in known | self._joining:
                self._joining.add(device.dsn)
                self._entry.async_create_background_task(
                    self._hass,
                    self._async_add_machine(device),
                    f"{DOMAIN} add machine",
                )

    async def _async_add_machine(self, device: AylaDevice) -> None:
        """Set up a machine that joined the account while we are running."""
        try:
            coord = self._pending.get(device.dsn)
            if coord is None:
                coord = DelonghiCoordinator(
                    self._hass, self._entry, self.client, device
                )
                await coord.async_load_learned()
                self._pending[device.dsn] = coord
            await coord.async_refresh()
            if not coord.last_update_success:
                return  # tried again with the next machine list
            del self._pending[device.dsn]
            coord.on_machines_listed = self.async_machines_listed
            self.coordinators.append(coord)
            _LOGGER.info("New machine on the account: %s", device.name)
            for add_machine in self._machine_callbacks:
                add_machine(coord)
        finally:
            self._joining.discard(device.dsn)

    @callback
    def _remove_gone_machines(self) -> None:
        """Remove machines that have been off the account's list for long enough."""
        registry = dr.async_get(self._hass)
        now = time.monotonic()
        gone: dict[str, float] = {}
        for device in dr.async_entries_for_config_entry(registry, self._entry.entry_id):
            dsns = machine_dsns(device)
            if not dsns or dsns & self._listed:
                continue
            since = self._missing_since.get(device.id, now)
            if now - since < MACHINE_REMOVAL_DELAY:
                gone[device.id] = since
                continue
            _LOGGER.info(
                "Removing %s: it is no longer listed on the account", device.name
            )
            for coord in [c for c in self.coordinators if c.device.dsn in dsns]:
                self.coordinators.remove(coord)
                self._entry.async_create_background_task(
                    self._hass, coord.async_shutdown(), f"{DOMAIN} remove machine"
                )
            registry.async_remove_device(device.id)
        self._missing_since = gone
