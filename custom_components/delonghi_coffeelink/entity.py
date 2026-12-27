"""Common base of every De'Longhi entity."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, PROJECT_URL
from .coordinator import DelonghiCoordinator


class DelonghiEntity(CoordinatorEntity[DelonghiCoordinator]):
    """One entity of one machine, identified by the machine's DSN."""

    _attr_has_entity_name = True

    def __init__(self, coord: DelonghiCoordinator, unique_suffix: str) -> None:
        """Bind the entity to its machine; the suffix doubles as translation key."""
        super().__init__(coord)
        device = coord.device
        self._attr_unique_id = f"{device.dsn}_{unique_suffix}"
        self._attr_translation_key = unique_suffix
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.dsn)},
            name=device.name or f"DeLonghi {device.dsn}",
            manufacturer=MANUFACTURER,
            model=device.oem_model or device.model,
            sw_version=device.sw_version,
            serial_number=device.dsn,
            configuration_url=PROJECT_URL,
        )
