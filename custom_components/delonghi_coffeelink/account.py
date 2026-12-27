"""One De'Longhi account at runtime: its cloud client and its machines.

Every poll already lists all machines of the account, so machines that are added
to it are noticed here without a single extra request.
"""

from collections.abc import Callable
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .ayla_client import AylaDevice, DelonghiAylaClient, mask_dsn
from .const import DOMAIN
from .coordinator import DelonghiCoordinator, learn_issue_id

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
        """Set up machines that are new on the account's list.

        A machine missing from the list is left alone, however long it is gone.
        An incomplete answer of the cloud, another region or a machine being
        paired anew looks just like one that was given away, and removing it
        would cost the user its entities, names and automations. Deleting it by
        hand is allowed instead (see async_remove_config_entry_device).
        """
        self._listed = {device.dsn for device in devices}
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
            _LOGGER.info("New machine on the account: %s", mask_dsn(device.name))
            for add_machine in self._machine_callbacks:
                add_machine(coord)
        finally:
            self._joining.discard(device.dsn)

    async def async_forget(self, dsns: set[str]) -> None:
        """Let go of machines whose device the user deletes.

        A machine that returns to the account later then counts as a new one
        and gets its entities back.
        """
        gone = [coord for coord in self.coordinators if coord.device.dsn in dsns]
        gone += [self._pending.pop(dsn) for dsn in dsns & self._pending.keys()]
        for coord in gone:
            if coord in self.coordinators:
                self.coordinators.remove(coord)
            await coord.async_shutdown()
        for dsn in dsns:
            ir.async_delete_issue(self._hass, DOMAIN, learn_issue_id(dsn))
