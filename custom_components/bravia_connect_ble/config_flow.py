"""Config flow for BRAVIA Connect BLE.

Devices are discovered through Home Assistant's Bluetooth stack.

Identity is the device NAME, never the address: the bar advertises
with a rotating private address (observed: three different addresses
within ~30 minutes, rotating on connection events too), so an entry
keyed by address -- as v0.1.0 did -- produced a duplicate config entry
at every rotation. The user-set name in the advertisement
("LE_<room name>") is stable across rotations, so it is used as the
config entry's unique id. Re-discovery of the same bar then aborts as
already_configured and *updates* the stored address on the existing
entry (via _abort_if_unique_id_configured(updates=...)) instead of
creating a duplicate. At runtime the hub likewise re-resolves the
bar's current address by advertisement fingerprint on every reconnect
(see matching.py). Consequence: renaming the bar in the Sony app
changes its identity here too -- the integration must then be removed
and re-added.

v0.2.1: the name itself has variants. The bar is seen under a full
name ("LE_<room>", sometimes the bare "<room>") and under a TRUNCATED
form ("LE_リビン…") when the advertisement packet is short on space.
v0.2.0 derived the unique id from the raw name string, so a discovery
carrying the truncated variant produced a different unique id than
the full-name entry and a duplicate was created on real hardware.
Two defences now: the unique id is the *canonical* name (platform
prefix stripped -- see matching.canonical_name), and before creating
an entry both steps scan ALL existing entries and prefix-match the
candidate name against each stored name (truncation-tolerant,
matching.names_refer_to_same_bar). A match refreshes that entry's
stored address/name (the fuller name wins) and aborts as
already_configured. Entries created by v0.2.0 keep their raw-name
unique id -- there is deliberately no unique-id migration; the scan
is what protects them.

v0.2.2: the bar sometimes advertises with NO name at all (after a
phone-app session; in Bluetooth-input mode) -- habluetooth then
reports the address itself as the discovery's name. A nameless
discovery must never become an address-keyed entry: with an existing
entry it is treated as that bar (address refreshed, abort
already_configured); with none it aborts as name_not_available. The
user step likewise never offers nameless sightings. At runtime the
hub accepts such advertisements by fingerprint alone (matching
tier 2), which is what lets it reconnect after app use.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import CONF_ADDRESS, CONF_NAME, DEFAULT_NAME, DOMAIN
from .matching import (
    advertised_name_unusable,
    fuller_name,
    is_soundbar_advertisement,
    names_refer_to_same_bar,
    unique_id_for_name,
)

_LOGGER = logging.getLogger(__name__)


def _is_soundbar(service_info: BluetoothServiceInfoBleak) -> bool:
    """Check whether a discovered device looks like a supported soundbar."""
    adv = service_info.advertisement
    return is_soundbar_advertisement(
        adv.service_uuids, adv.manufacturer_data, service_info.name
    )


def _freshness(info: BluetoothServiceInfoBleak) -> tuple[float, float]:
    """Sort key for competing advertisements of the same bar: HA's
    history can hold both the live entry and a stale one from before
    an address rotation, so prefer the most recently seen, then the
    strongest signal."""
    return (getattr(info, "time", 0.0) or 0.0, getattr(info, "rssi", -999) or -999)


class BraviaConnectBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for BRAVIA Connect BLE."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: BluetoothServiceInfoBleak | None = None

    def _configured_entry_for_name(self, candidate_name: str | None):
        """Return an existing entry for the same bar, matched by name.

        The match is variant-tolerant (matching.names_refer_to_same_bar):
        a candidate carrying the truncated name still finds the entry
        created under the full name, and vice versa. This is the
        v0.2.1 defence the raw unique-id check cannot provide, because
        a truncation cannot be canonicalized from its string alone.
        """
        if not candidate_name:
            return None
        for entry in self._async_current_entries():
            if names_refer_to_same_bar(entry.data.get(CONF_NAME), candidate_name):
                return entry
        return None

    def _refresh_existing_entry(
        self, entry, *, address: str, name: str | None
    ) -> ConfigFlowResult:
        """Refresh an existing entry's stored address/name in place and
        abort as already_configured.

        The fuller name variant wins (a truncated stored name is
        upgraded, a full one never downgraded). Done via
        async_update_entry directly -- the manual equivalent of
        _abort_if_unique_id_configured(updates=...), minus its reload
        behaviour: this integration registers no update listener and
        bookkeeping must not drop a healthy connection.
        """
        updates: dict[str, Any] = {CONF_ADDRESS: address}
        fuller = fuller_name(entry.data.get(CONF_NAME), name)
        if fuller:
            updates[CONF_NAME] = fuller
        if any(entry.data.get(key) != value for key, value in updates.items()):
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **updates}
            )
        return self.async_abort(reason="already_configured")

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a flow initialized by Bluetooth discovery."""
        if not _is_soundbar(discovery_info):
            return self.async_abort(reason="not_supported")
        # v0.2.2: a discovery whose advertisement carries no usable
        # name (habluetooth reports the address itself as the name --
        # seen live 2026-11-21 after a phone-app session) must not
        # create an entry keyed to the address: the address rotates,
        # so every rotation would spawn a duplicate. If exactly one
        # bar is already configured, this discovery is that bar (the
        # fd82 + Sony fingerprint matched in _is_soundbar): refresh
        # the entry's stored address, keep its name, and abort.
        # v0.3.1: with several entries configured, a nameless
        # discovery cannot be attributed to any one of them -- the
        # fingerprint does not distinguish two bars -- so abort
        # instead of overwriting the first entry with another bar's
        # address. If nothing is configured yet, identity likewise
        # cannot be established from a nameless advertisement -- ask
        # for a retry while the bar is advertising its name (e.g. in
        # TV input).
        if advertised_name_unusable(discovery_info.name, discovery_info.address):
            entries = self._async_current_entries()
            if len(entries) == 1:
                return self._refresh_existing_entry(
                    entries[0],
                    address=discovery_info.address,
                    name=None,
                )
            return self.async_abort(reason="name_not_available")
        # v0.2.1: first, the variant-tolerant scan of existing entries.
        # A discovery under a truncated (or prefix-less) name variant
        # must land on the entry created under another variant of the
        # same name, not create a second entry for the same bar.
        existing = self._configured_entry_for_name(discovery_info.name)
        if existing is not None:
            return self._refresh_existing_entry(
                existing,
                address=discovery_info.address,
                name=discovery_info.name,
            )
        # Unique id = the canonical device name (stable across the
        # bar's private address rotations), NOT the address seen at
        # discovery time. If this bar is already configured under that
        # id, abort and refresh the stored address/name on the
        # existing entry instead of creating a duplicate entry.
        await self.async_set_unique_id(
            unique_id_for_name(discovery_info.name) or discovery_info.address
        )
        self._abort_if_unique_id_configured(
            updates={
                CONF_ADDRESS: discovery_info.address,
                CONF_NAME: discovery_info.name or DEFAULT_NAME,
            }
        )
        self._discovered = discovery_info
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm setup of a Bluetooth-discovered soundbar."""
        assert self._discovered is not None
        if user_input is not None:
            name = self._discovered.name or DEFAULT_NAME
            return self.async_create_entry(
                title=name,
                data={
                    CONF_ADDRESS: self._discovered.address,
                    CONF_NAME: name,
                },
            )
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": self._discovered.name or DEFAULT_NAME,
                "address": self._discovered.address,
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow started from the integrations page."""
        current_entries = self._async_current_entries()
        configured_unique_ids = {
            entry.unique_id for entry in current_entries if entry.unique_id
        }
        configured_addresses = {
            entry.data.get(CONF_ADDRESS) for entry in current_entries
        }
        configured_names = [
            entry.data.get(CONF_NAME) for entry in current_entries
        ]
        # Collect discovered soundbars, skipping ones that are already
        # configured (matched by their stable name-based unique id, by
        # the address an existing entry currently stores, or -- v0.2.1
        # -- by a variant-tolerant name match against the stored
        # names, which also catches entries created by v0.2.0 under a
        # raw-name unique id). HA's history can list the same bar at
        # both its current and a previous address, and under both its
        # full and truncated name; collapse those sightings to the
        # freshest one.
        kept: list[BluetoothServiceInfoBleak] = []
        for info in async_discovered_service_info(self.hass):
            if not _is_soundbar(info):
                continue
            # v0.2.2: never offer a nameless sighting in the picker --
            # selecting one would create an address-keyed entry (the
            # bluetooth-step handler for nameless discoveries covers
            # the already-configured case).
            if advertised_name_unusable(info.name, info.address):
                continue
            unique_id = unique_id_for_name(info.name)
            if unique_id is not None and unique_id in configured_unique_ids:
                continue
            if info.address in configured_addresses:
                continue
            if any(
                names_refer_to_same_bar(stored_name, info.name)
                for stored_name in configured_names
            ):
                continue
            for idx, previous in enumerate(kept):
                if previous.address == info.address or names_refer_to_same_bar(
                    previous.name, info.name
                ):
                    if _freshness(info) > _freshness(previous):
                        kept[idx] = info
                    break
            else:
                kept.append(info)
        discovered = {info.address: info for info in kept}
        if user_input is not None:
            address = user_input.get(CONF_ADDRESS) or user_input.get("manual_address")
            if address:
                address = address.strip()
                info = discovered.get(address)
                if info is None and address in configured_addresses:
                    return self.async_abort(reason="already_configured")
                # v0.2.1: same variant-tolerant scan as the bluetooth
                # step, in case the picked sighting names a configured
                # bar under another name variant.
                if info is not None:
                    existing = self._configured_entry_for_name(info.name)
                    if existing is not None:
                        return self._refresh_existing_entry(
                            existing, address=address, name=info.name
                        )
                name = (info.name if info else None) or DEFAULT_NAME
                # Same identity rule as the bluetooth step: unique id
                # from the canonical device name, falling back to the
                # address only when no name is known (manual entry).
                await self.async_set_unique_id(
                    unique_id_for_name(info.name if info else None) or address
                )
                self._abort_if_unique_id_configured(
                    updates={CONF_ADDRESS: address, CONF_NAME: name}
                )
                return self.async_create_entry(
                    title=name,
                    data={CONF_ADDRESS: address, CONF_NAME: name},
                )
        if discovered:
            schema = vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            addr: f"{info.name or DEFAULT_NAME} ({addr})"
                            for addr, info in discovered.items()
                        }
                    )
                }
            )
        else:
            # Nothing discovered right now: allow manual address entry.
            schema = vol.Schema({vol.Required("manual_address"): str})
        return self.async_show_form(step_id="user", data_schema=schema)
