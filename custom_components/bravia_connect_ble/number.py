"""Subwoofer volume number entity for a BRAVIA Connect BLE soundbar."""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SUBWOOFER_MAX, SUBWOOFER_MIN
from .hub import BraviaConnectBleHub

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the subwoofer volume number from a config entry."""
    hub: BraviaConnectBleHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([BraviaBarSubwooferNumber(hub, entry)])


class BraviaBarSubwooferNumber(NumberEntity):
    """Subwoofer volume (-10..+10) of the soundbar."""

    _attr_has_entity_name = True
    _attr_name = "Subwoofer volume"
    _attr_icon = "mdi:speaker-multiple"
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = SUBWOOFER_MIN
    _attr_native_max_value = SUBWOOFER_MAX
    _attr_native_step = 1

    def __init__(self, hub: BraviaConnectBleHub, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_subwoofer"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._hub.register_listener(self._hub_updated))

    @callback
    def _hub_updated(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._hub.available

    @property
    def native_value(self) -> float | None:
        if self._hub.subwoofer_volume is None:
            return None
        return float(self._hub.subwoofer_volume)

    async def async_set_native_value(self, value: float) -> None:
        if not await self._hub.async_set_subwoofer_volume(int(value)):
            _LOGGER.warning(
                "subwoofer volume command was not accepted by the soundbar"
            )
