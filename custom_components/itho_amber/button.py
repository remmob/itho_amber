"""Button platform: export the settings to CSV."""

from __future__ import annotations

from typing import Optional

from homeassistant.components.button import ButtonEntity
from homeassistant.const import CONF_NAME, EntityCategory

from .const import (
    ATTR_COPYRIGHT,
    ATTR_MANUFACTURER,
    ATTR_SW_VERSION,
    DEFAULT_NAME,
    DOMAIN,
)
from .export import async_export_csv


async def async_setup_entry(hass, entry, async_add_entities):
    hub_name = entry.data[CONF_NAME]

    device_info = {
        "identifiers": {(DOMAIN, hub_name)},
        "name": DEFAULT_NAME,
        "model": ATTR_MANUFACTURER,
        "manufacturer": ATTR_COPYRIGHT,
        "sw_version": ATTR_SW_VERSION,
    }

    async_add_entities([AmberExportButton(hub_name, device_info)])
    return True


class AmberExportButton(ButtonEntity):
    """Write all settings to a CSV file and offer it for download."""

    _attr_icon = "mdi:file-delimited-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, platform_name: str, device_info):
        self._platform_name = platform_name
        self._attr_device_info = device_info

    @property
    def name(self):
        return f"{self._platform_name} Export CSV"

    @property
    def unique_id(self) -> Optional[str]:
        return f"{self._platform_name}_export_csv"

    async def async_press(self) -> None:
        await async_export_csv(self.hass, self._platform_name)
