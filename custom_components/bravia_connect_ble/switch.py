"""Switches for a BRAVIA Connect BLE soundbar (night mode, pairing)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .hub import BraviaConnectBleHub

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switches from a config entry."""
    hub: BraviaConnectBleHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [BraviaBarNightModeSwitch(hub, entry), BraviaBarPairingModeSwitch(hub, entry)]
    )


class BraviaBarNightModeSwitch(SwitchEntity):
    """Night mode (sound_setting.night_mode) of the soundbar."""

    _attr_has_entity_name = True
    _attr_name = "Night mode"
    _attr_icon = "mdi:weather-night"

    def __init__(self, hub: BraviaConnectBleHub, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_night_mode"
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
    def is_on(self) -> bool | None:
        return self._hub.night_mode

    async def async_turn_on(self, **kwargs: Any) -> None:
        if not await self._hub.async_set_night_mode(True):
            _LOGGER.warning("night mode command was not accepted by the soundbar")

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not await self._hub.async_set_night_mode(False):
            _LOGGER.warning("night mode command was not accepted by the soundbar")


class BraviaBarPairingModeSwitch(SwitchEntity):
    """Bluetooth audio pairing mode (bluetooth_setting.pairing_mode).

    Turning it on asks the soundbar to enter pairing standby, the
    state the Sony app triggers when registering a new Bluetooth
    audio device. The A2DP slot status/result are exposed as
    attributes so a pairing attempt can be followed from HA.
    """

    _attr_has_entity_name = True
    _attr_name = "Bluetooth pairing mode"
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, hub: BraviaConnectBleHub, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_pairing_mode"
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
    def is_on(self) -> bool | None:
        return self._hub.pairing_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "a2dp_status": self._hub.pairing_status,
            "a2dp_result": self._hub.pairing_result,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        if not await self._hub.async_set_pairing_mode(True):
            _LOGGER.warning("pairing mode command was not accepted by the soundbar")

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not await self._hub.async_set_pairing_mode(False):
            _LOGGER.warning(
                "pairing mode off command was not accepted by the soundbar"
            )
