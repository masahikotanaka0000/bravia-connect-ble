"""Media player for a BRAVIA Connect BLE soundbar."""

from __future__ import annotations

import logging

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SOURCES
from .hub import BraviaConnectBleHub

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the media player from a config entry."""
    hub: BraviaConnectBleHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([BraviaBarMediaPlayer(hub, entry)])


class BraviaBarMediaPlayer(MediaPlayerEntity):
    """Representation of the soundbar as a media player."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )
    _attr_source_list = SOURCES

    def __init__(self, hub: BraviaConnectBleHub, entry: ConfigEntry) -> None:
        self._hub = hub
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_media_player"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            manufacturer="Sony",
            model="HT-B600",
            name=hub.name,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to hub state updates (push; no polling)."""
        self.async_on_remove(self._hub.register_listener(self._hub_updated))

    @callback
    def _hub_updated(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._hub.available

    @property
    def state(self) -> MediaPlayerState | None:
        if self._hub.power is None:
            return None
        return MediaPlayerState.ON if self._hub.power else MediaPlayerState.OFF

    @property
    def volume_level(self) -> float | None:
        if self._hub.volume is None:
            return None
        return self._hub.volume / 100

    @property
    def volume_step(self) -> float:
        # The bar's volume is an integer 0..100 -> 1/100 steps in HA terms.
        return 0.01

    @property
    def is_volume_muted(self) -> bool | None:
        return self._hub.mute

    @property
    def source(self) -> str | None:
        return self._hub.source

    async def async_turn_on(self) -> None:
        if not await self._hub.async_set_power(True):
            _LOGGER.warning("turn_on command was not accepted by the soundbar")

    async def async_turn_off(self) -> None:
        if not await self._hub.async_set_power(False):
            _LOGGER.warning("turn_off command was not accepted by the soundbar")

    async def async_set_volume_level(self, volume: float) -> None:
        if not await self._hub.async_set_volume(round(volume * 100)):
            _LOGGER.warning("volume command was not accepted by the soundbar")

    async def async_mute_volume(self, mute: bool) -> None:
        if not await self._hub.async_set_mute(mute):
            _LOGGER.warning("mute command was not accepted by the soundbar")

    async def async_select_source(self, source: str) -> None:
        if not await self._hub.async_set_source(source):
            _LOGGER.warning("source command was not accepted by the soundbar")
