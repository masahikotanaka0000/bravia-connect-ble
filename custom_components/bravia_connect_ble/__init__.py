"""BRAVIA Connect BLE integration.

Controls Sony soundbars that expose the BRAVIA Connect "Tandem Over Ble"
GATT platform (confirmed: HT-B600 / BRAVIA Theatre Bar 6) directly over
Bluetooth Low Energy, using Home Assistant's Bluetooth stack.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_ADDRESS, CONF_NAME, DEFAULT_NAME, DOMAIN
from .hub import BraviaConnectBleHub

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER, Platform.NUMBER, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up BRAVIA Connect BLE from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    name: str = entry.data.get(CONF_NAME) or DEFAULT_NAME
    hub = BraviaConnectBleHub(hass, address, name, entry_id=entry.entry_id)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub
    await hub.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # No config-entry update listener is registered on purpose: the
    # only writer of entry.data is the integration itself (the hub
    # writes back the bar's current address when it rotates, and the
    # config flow refreshes address/name on re-discovery). Reloading
    # on those bookkeeping updates would needlessly drop a healthy
    # connection; there is no user-editable data to react to.
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hub: BraviaConnectBleHub = hass.data[DOMAIN].pop(entry.entry_id)
        await hub.async_stop()
    return unload_ok
