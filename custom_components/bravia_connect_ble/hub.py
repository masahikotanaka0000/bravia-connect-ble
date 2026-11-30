"""Hub: owns the BLE connection to one BRAVIA Connect BLE soundbar.

Connection model: one persistent connection, maintained by a background
task with exponential-backoff reconnects. All device I/O is serialized
through a single asyncio.Lock. State is kept in a local cache that is
updated from NOTIFY_STATES pushes, GetStates responses and successful
ExecCommand results, plus a GetStates refresh on every (re)connect and a
slow periodic refresh (60 s) as a fallback.

Wedge recovery: the bar's TOB layer can wedge when a request never gets
its transport ACK. When an RPC times out we therefore tear the whole
connection down and re-establish it, instead of retrying in place.

Address rotation: the bar advertises with rotating private addresses
(observed: three addresses within ~30 minutes, rotating on connection
events too). Identity is therefore the advertisement fingerprint, not
the address: every (re)connect resolves the bar's *current* address
from HA's discovered devices by fingerprint (fd82 service UUID + Sony
manufacturer id + the stored device name, matched truncation-tolerantly
-- see matching.py), preferring the freshest advertisement, and the
resolved address is written back to the config entry. The stored
address is only a last resort for when the bar is absent from the
discovered set. (v0.1.0 asked the Bluetooth stack for the stored
address first and fell back to fingerprint matching only when that
returned nothing; HA's address history keeps answering for
rotated-away addresses, so after a rotation the hub stayed pinned to
the dead address and never reconnected.)
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable

from bleak import BleakClient
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components.bluetooth import (
    async_ble_device_from_address,
    async_discovered_service_info,
)
from homeassistant.core import HomeAssistant

from .const import (
    ALIAS_MUTE,
    ALIAS_NIGHT_MODE,
    ALIAS_PAIRING_MODE,
    ALIAS_PAIRING_RESULT,
    ALIAS_PAIRING_STATUS,
    ALIAS_POWER,
    ALIAS_SOURCE,
    ALIAS_SUBWOOFER_VOLUME,
    ALIAS_VOLUME,
    CONF_ADDRESS,
    CONF_NAME,
    PAIRING_MODES,
    PAIRING_RESULTS,
    PAIRING_STATUSES,
    SOURCES,
    STATE_ALIASES,
)
from .matching import (
    advertised_name_unusable,
    find_soundbar,
    find_soundbar_with_tier,
    fuller_name,
)
from .tob import (
    CHAR_DETERMINE_MTU,
    CHAR_FROM_BAR,
    CHAR_INTERFACE_VERSION,
    MSG_EXEC_COMMAND_REQUEST,
    MSG_EXEC_COMMAND_RESPONSE,
    MSG_GET_STATES_REQUEST,
    MSG_GET_STATES_RESPONSE,
    MSG_NOTIFY_STATES_RESPONSE,
    TobLink,
    build_exec_command_body,
    build_get_states_body,
    parse_exec_response,
    parse_states_body,
)

_LOGGER = logging.getLogger(__name__)

_REFRESH_INTERVAL = 60.0
_RPC_TIMEOUT = 10.0
_MTU_HANDSHAKE_TIMEOUT = 6.0
_BACKOFF_INITIAL = 5.0
_BACKOFF_MAX = 120.0
# Repeat the reconnect-failure warning every N consecutive failures so
# a permanently unreachable bar stays visible without spamming the log.
_WARN_EVERY_N_FAILURES = 10


class TobError(Exception):
    """A TOB protocol/transport failure."""


class BraviaConnectBleHub:
    """Connection and state cache for one soundbar."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        name: str,
        entry_id: str | None = None,
    ) -> None:
        self._hass = hass
        self._address = address
        self._name = name
        self._entry_id = entry_id
        self._listeners: list[Callable[[], None]] = []

        # State cache (None = not known yet).
        self.power: bool | None = None
        self.volume: int | None = None
        self.mute: bool | None = None
        self.source: str | None = None
        self.subwoofer_volume: int | None = None
        self.night_mode: bool | None = None
        self.pairing_mode: bool | None = None
        self.pairing_status: str | None = None
        self.pairing_result: str | None = None

        self._client: BleakClient | None = None
        self._link: TobLink | None = None
        self._connected = False
        self._io_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._disconnect_event = asyncio.Event()
        self._connect_task: asyncio.Task | None = None
        self._pending_type: bytes | None = None
        self._pending_future: asyncio.Future[bytes] | None = None

    # -- properties used by entities -------------------------------------

    @property
    def name(self) -> str:
        return self._name

    @property
    def address(self) -> str:
        return self._address

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def available(self) -> bool:
        return self._connected and self.power is not None

    # -- listener plumbing -------------------------------------------------

    def register_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register a state-change callback; returns an unsubscribe callable."""
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - a bad listener must not kill the hub
                _LOGGER.exception("listener raised")

    # -- lifecycle ---------------------------------------------------------

    async def async_start(self) -> None:
        """Start the background connection loop."""
        self._stop_event.clear()
        self._connect_task = asyncio.create_task(self._connection_loop())

    async def async_stop(self) -> None:
        """Stop the hub and drop the connection."""
        self._stop_event.set()
        self._disconnect_event.set()
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        if self._connect_task is not None:
            self._connect_task.cancel()
            try:
                await self._connect_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._connect_task = None

    async def _connection_loop(self) -> None:
        backoff = _BACKOFF_INITIAL
        failures = 0
        while not self._stop_event.is_set():
            try:
                await self._serve_once()
                backoff = _BACKOFF_INITIAL
                failures = 0
            except Exception as err:  # noqa: BLE001 - keep retrying forever
                failures += 1
                if failures == 1 or failures % _WARN_EVERY_N_FAILURES == 0:
                    # Connection failures used to be debug-only, so a bar
                    # that never reconnects left the normal log blank
                    # (seen live 2026-11-21: a reload did not help and the
                    # log showed only the "custom integration" warnings).
                    # Surface the first failure and a periodic reminder at
                    # warning level, with whether the bar is visible in
                    # Bluetooth discovery -- that single fact separates
                    # "bar not advertising" from "connect handshake fails".
                    _LOGGER.warning(
                        "connection to soundbar %s failed "
                        "(%s consecutive attempt(s); bar seen in "
                        "Bluetooth discovery: %s; last error: %s: %s); "
                        "retrying",
                        self._name,
                        failures,
                        self._bar_seen_in_discovery(),
                        type(err).__name__,
                        err,
                    )
                else:
                    _LOGGER.debug("connect/serve failed: %s", err)
            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, _BACKOFF_MAX)

    # -- connection establishment ------------------------------------------

    def _bar_seen_in_discovery(self) -> bool | None:
        """Whether the bar is visible in HA's Bluetooth discovery set.

        Read-only diagnostic for the reconnect-failure warning: True
        means the bar is advertising and the failure is in the connect
        handshake, False means it is not advertising at all. None if
        the check itself fails.
        """
        try:
            return (
                find_soundbar(
                    async_discovered_service_info(self._hass), self._name
                )
                is not None
            )
        except Exception:  # noqa: BLE001
            return None

    def _resolve_device(self):
        """Find the BLEDevice for the bar in HA's Bluetooth stack.

        Identity is the advertisement fingerprint, NOT the address.
        The bar rotates its private address every few minutes, and
        ``async_ble_device_from_address`` is a plain lookup in HA's
        address-keyed history, which keeps returning a device for the
        rotated-away address long after the bar has moved on -- asking
        by address first (the v0.1.0 order) can therefore pin us to a
        dead address forever. Instead, scan the discovered service
        infos for the fingerprint (fd82 + Sony manufacturer id + the
        stored device name) and take the freshest match; the stored
        address is only a last resort for when the bar is not in the
        discovered set at all.
        """
        match, tier = find_soundbar_with_tier(
            async_discovered_service_info(self._hass), self._name
        )
        if match is not None:
            if tier == 2:
                # v0.2.2: the bar is advertising without its name
                # (seen after phone-app sessions / in Bluetooth-input
                # mode); the fd82 + Sony fingerprint alone identified
                # it. Say so at INFO so the log shows why the stored
                # name could not be used this time.
                _LOGGER.debug(
                    "soundbar found by fingerprint "
                    "(no name in advertisement): %s",
                    match.address,
                )
            if match.address != self._address:
                _LOGGER.debug(
                    "soundbar address changed: %s -> %s",
                    self._address,
                    match.address,
                )
                self._address = match.address
            # Name write-back (v0.2.1): an entry created from a
            # truncated advertisement (the surviving field entry was:
            # "LE_リビン…") upgrades its stored name when a fuller
            # variant is sighted; a full stored name is never
            # downgraded to a truncation. fuller_name only upgrades
            # within a matching name family, so identity is never
            # swapped on an unrelated sighting. v0.2.2: an unusable
            # advertised name (missing, or the address itself) must
            # never be written back -- it would replace the bar's
            # identity with a rotating address.
            adv_name = getattr(match, "name", None)
            if not advertised_name_unusable(adv_name, match.address):
                fuller = fuller_name(self._name, adv_name)
                if fuller is not None and fuller != self._name:
                    _LOGGER.debug(
                        "soundbar name upgraded: %s -> %s", self._name, fuller
                    )
                    self._name = fuller
            self._persist_entry_data()
            return match.device
        return async_ble_device_from_address(self._hass, self._address)

    def _persist_entry_data(self) -> None:
        """Write the resolved address/name back to the config entry.

        Keeps the stored address (and everything derived from it)
        current across rotations, and the stored name at its fullest
        seen variant. Best effort: a failure here must not break the
        connection loop. Note the integration registers no
        config-entry update listener (see __init__.py), so this
        bookkeeping update does not trigger a reload.
        """
        if self._entry_id is None:
            return
        try:
            entry = self._hass.config_entries.async_get_entry(self._entry_id)
            if entry is None:
                return
            if (
                entry.data.get(CONF_ADDRESS) == self._address
                and entry.data.get(CONF_NAME) == self._name
            ):
                return
            self._hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_ADDRESS: self._address,
                    CONF_NAME: self._name,
                },
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("could not persist resolved address/name", exc_info=True)

    def _on_disconnect(self, _client: BleakClient) -> None:
        _LOGGER.debug("BLE disconnected")
        self._disconnect_event.set()

    async def _serve_once(self) -> None:
        bleak_device = self._resolve_device()
        if bleak_device is None:
            raise TobError("soundbar not present in the Bluetooth stack")
        try:
            # Available in bleak-retry-connector; harmless if unsupported.
            result = _close_stale_connections(bleak_device.address)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001
            pass
        self._disconnect_event.clear()
        client = await establish_connection(
            BleakClientWithServiceCache,
            bleak_device,
            bleak_device.name or self._name,
            disconnected_callback=self._on_disconnect,
            max_attempts=3,
        )
        self._client = client
        receiver: asyncio.Task | None = None
        try:
            link = await self._prep_session(client)
            self._link = link
            receiver = asyncio.create_task(self._receiver_loop(link))
            self._connected = True
            self._notify_listeners()
            _LOGGER.debug("connected to soundbar %s", bleak_device.address)
            await self.async_refresh()
            while (
                not self._disconnect_event.is_set()
                and not self._stop_event.is_set()
            ):
                try:
                    await asyncio.wait_for(
                        self._disconnect_event.wait(), timeout=_REFRESH_INTERVAL
                    )
                except asyncio.TimeoutError:
                    await self.async_refresh()
        finally:
            self._connected = False
            self._link = None
            self._client = None
            self._notify_listeners()
            if receiver is not None:
                receiver.cancel()
            try:
                await client.stop_notify(CHAR_FROM_BAR)
            except Exception:  # noqa: BLE001
                pass
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def _prep_session(self, client: BleakClient) -> TobLink:
        """Run the proven session preparation and return a live TobLink."""
        # Sanity read: proves the link is real (guards against stale
        # "ghost" device objects in the Bluetooth stack).
        value = await asyncio.wait_for(
            client.read_gatt_char(CHAR_INTERFACE_VERSION), timeout=10
        )
        _LOGGER.debug("interface version: %r", bytes(value))

        mtu_event = asyncio.Event()
        mtu_payload: dict[str, bytes] = {}

        def _c93_callback(_sender, data: bytearray) -> None:
            mtu_payload["value"] = bytes(data)
            mtu_event.set()

        await client.start_notify(CHAR_DETERMINE_MTU, _c93_callback)
        try:
            await asyncio.wait_for(mtu_event.wait(), timeout=_MTU_HANDSHAKE_TIMEOUT)
        except asyncio.TimeoutError as err:
            raise TobError("MTU determination handshake timed out") from err
        finally:
            try:
                await client.stop_notify(CHAR_DETERMINE_MTU)
            except Exception:  # noqa: BLE001
                pass
        if mtu_payload.get("value") != b"\x01":
            _LOGGER.debug(
                "unexpected c93 payload: %s", mtu_payload.get("value", b"").hex()
            )
        # NOTE: c91 (writable value length) is intentionally never read --
        # it never answers on this device and would wedge the connection.

        link = TobLink(client)

        def _c67_callback(_sender, data: bytearray) -> None:
            link.feed(bytes(data))

        await client.start_notify(CHAR_FROM_BAR, _c67_callback)
        await asyncio.sleep(1.0)
        return link

    # -- message routing -----------------------------------------------------

    async def _receiver_loop(self, link: TobLink) -> None:
        """Drain complete TOB messages: pushes update the cache, RPC
        responses fulfill the pending waiter."""
        try:
            while True:
                msg_type, body = await link.messages.get()
                # v0.3.1: one malformed message must not kill this
                # loop -- an unhandled exception here used to end the
                # task silently while the hub still looked connected,
                # so state updates stopped until the next RPC timeout.
                try:
                    if msg_type == MSG_NOTIFY_STATES_RESPONSE:
                        self._apply_states(parse_states_body(body))
                    elif (
                        self._pending_future is not None
                        and not self._pending_future.done()
                        and msg_type == self._pending_type
                    ):
                        self._pending_future.set_result(body)
                    elif msg_type == MSG_GET_STATES_RESPONSE:
                        # Unsolicited/late state response: still useful.
                        self._apply_states(parse_states_body(body))
                    else:
                        _LOGGER.debug(
                            "unhandled TOB message %s (%d bytes)",
                            msg_type.hex(),
                            len(body),
                        )
                except Exception:  # noqa: BLE001 - drop the bad message, keep receiving
                    _LOGGER.debug(
                        "dropping malformed TOB message %s",
                        msg_type.hex(),
                        exc_info=True,
                    )
        except asyncio.CancelledError:
            raise

    def _apply_states(self, states: dict) -> None:
        changed = False

        def _upd(attr: str, value) -> None:
            nonlocal changed
            if value is not None and getattr(self, attr) != value:
                setattr(self, attr, value)
                changed = True

        # v0.3.1: apply values only when the wire type matches what
        # the alias means. bool("false") is True and int("abc")
        # raises, so unguarded coercion of a mistyped value could set
        # a wrong state or (before the receiver-loop guard) kill the
        # receiver task.
        def _as_bool(value) -> bool | None:
            if isinstance(value, bool):
                return value
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            return None

        def _as_int(value) -> int | None:
            if isinstance(value, bool):
                return None
            if isinstance(value, int):
                return value
            return None

        if ALIAS_POWER in states:
            _upd("power", _as_bool(states[ALIAS_POWER]))
        if ALIAS_VOLUME in states:
            _upd("volume", _as_int(states[ALIAS_VOLUME]))
        if ALIAS_MUTE in states:
            _upd("mute", _as_bool(states[ALIAS_MUTE]))
        if ALIAS_SOURCE in states:
            idx = states[ALIAS_SOURCE]
            if isinstance(idx, int) and 0 <= idx < len(SOURCES):
                _upd("source", SOURCES[idx])
        if ALIAS_SUBWOOFER_VOLUME in states:
            _upd("subwoofer_volume", _as_int(states[ALIAS_SUBWOOFER_VOLUME]))
        if ALIAS_NIGHT_MODE in states:
            _upd("night_mode", _as_bool(states[ALIAS_NIGHT_MODE]))
        if ALIAS_PAIRING_MODE in states:
            raw = states[ALIAS_PAIRING_MODE]
            if isinstance(raw, int) and 0 <= raw < len(PAIRING_MODES):
                _upd("pairing_mode", PAIRING_MODES[raw] == "pairing")
            elif isinstance(raw, str):
                _upd("pairing_mode", raw == "pairing")
        if ALIAS_PAIRING_STATUS in states:
            raw = states[ALIAS_PAIRING_STATUS]
            if isinstance(raw, int) and 0 <= raw < len(PAIRING_STATUSES):
                _upd("pairing_status", PAIRING_STATUSES[raw])
            elif isinstance(raw, str):
                _upd("pairing_status", raw)
        if ALIAS_PAIRING_RESULT in states:
            raw = states[ALIAS_PAIRING_RESULT]
            if isinstance(raw, int) and 0 <= raw < len(PAIRING_RESULTS):
                _upd("pairing_result", PAIRING_RESULTS[raw])
            elif isinstance(raw, str):
                _upd("pairing_result", raw)
        if changed:
            _LOGGER.debug(
                "state: power=%s volume=%s mute=%s source=%s sub=%s night=%s pairing=%s/%s/%s",
                self.power,
                self.volume,
                self.mute,
                self.source,
                self.subwoofer_volume,
                self.night_mode,
                self.pairing_mode,
                self.pairing_status,
                self.pairing_result,
            )
            self._notify_listeners()

    # -- RPC -----------------------------------------------------------------

    async def _rpc(
        self, msg_type: bytes, body: bytes, expect_type: bytes
    ) -> bytes | None:
        """Run one request/response exchange. Returns the response body,
        or None on failure (timeout also tears the connection down so the
        background loop reconnects -- wedge recovery)."""
        link = self._link
        if link is None or not self._connected:
            return None
        async with self._io_lock:
            if self._link is not link:
                return None
            loop = asyncio.get_running_loop()
            future: asyncio.Future[bytes] = loop.create_future()
            self._pending_type = expect_type
            self._pending_future = future
            try:
                if not await link.send_message(msg_type, body):
                    _LOGGER.warning("TOB transport ACK timeout; reconnecting")
                    await self._teardown()
                    return None
                try:
                    return await asyncio.wait_for(future, timeout=_RPC_TIMEOUT)
                except asyncio.TimeoutError:
                    _LOGGER.warning("TOB RPC response timeout; reconnecting")
                    await self._teardown()
                    return None
            finally:
                self._pending_type = None
                self._pending_future = None

    async def _teardown(self) -> None:
        """Force the connection down; the background loop will reconnect."""
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self._disconnect_event.set()

    async def async_refresh(self) -> bool:
        """Fetch the current state via GET_STATES."""
        resp = await self._rpc(
            MSG_GET_STATES_REQUEST,
            build_get_states_body(STATE_ALIASES),
            MSG_GET_STATES_RESPONSE,
        )
        if resp is None:
            return False
        self._apply_states(parse_states_body(resp))
        return True

    # -- commands ------------------------------------------------------------

    async def _exec(self, alias: str, **value) -> bool:
        resp = await self._rpc(
            MSG_EXEC_COMMAND_REQUEST,
            build_exec_command_body(alias, **value),
            MSG_EXEC_COMMAND_RESPONSE,
        )
        return resp is not None and parse_exec_response(resp)

    async def async_set_power(self, on: bool) -> bool:
        if await self._exec(ALIAS_POWER, bool_value=on):
            self.power = on
            self._notify_listeners()
            return True
        return False

    async def async_set_volume(self, volume: int) -> bool:
        volume = max(0, min(100, int(volume)))
        if await self._exec(ALIAS_VOLUME, int_value=volume):
            self.volume = volume
            self._notify_listeners()
            return True
        return False

    async def async_set_mute(self, mute: bool) -> bool:
        if await self._exec(ALIAS_MUTE, bool_value=mute):
            self.mute = mute
            self._notify_listeners()
            return True
        return False

    async def async_set_source(self, source: str) -> bool:
        if source not in SOURCES:
            return False
        # playback_control.function is enum-as-int for reads, but per
        # pybravia-connect's capability-typed value encoding it is *set*
        # with a string value (the enum member name).
        if await self._exec(ALIAS_SOURCE, string_value=source):
            self.source = source
            self._notify_listeners()
            return True
        return False

    async def async_set_subwoofer_volume(self, volume: int) -> bool:
        volume = max(-10, min(10, int(volume)))
        if await self._exec(ALIAS_SUBWOOFER_VOLUME, int_value=volume):
            self.subwoofer_volume = volume
            self._notify_listeners()
            return True
        return False

    async def async_set_night_mode(self, on: bool) -> bool:
        if await self._exec(ALIAS_NIGHT_MODE, bool_value=on):
            self.night_mode = on
            self._notify_listeners()
            return True
        return False

    async def async_set_pairing_mode(self, on: bool) -> bool:
        """Start/stop Bluetooth audio pairing mode (Bb, enum-as-int)."""
        if await self._exec(ALIAS_PAIRING_MODE, int_value=0 if on else 1):
            self.pairing_mode = on
            self._notify_listeners()
            return True
        return False


def _close_stale_connections(address: str):
    """Best-effort wrapper around bleak-retry-connector's stale cleanup."""
    from bleak_retry_connector import close_stale_connections_by_address

    return close_stale_connections_by_address(address)
