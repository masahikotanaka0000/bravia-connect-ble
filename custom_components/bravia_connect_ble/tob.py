"""Tandem-Over-Ble (TOB) wire protocol for Sony BRAVIA Connect BLE devices.

This module is a faithful port of the protocol implementation that was
verified byte-for-byte against a real HT-B600 soundbar (phase 3 probes,
2026-11-21). It has no Home Assistant imports so it can be unit-checked
standalone (see tools/check_frames.py in the repository).

Protocol summary (reverse engineered from the BRAVIA Connect app and
validated on hardware):

- Transport: BLE GATT service e25 ("Tandem SSH"), characteristic c66
  (write, phone -> bar) and c67 (notify, bar -> phone), inside the Sony
  UUID family 5b833xxx-6bc7-4802-8e9a-723ceca4bd8f.
- Session prep: subscribe c93, wait for value 0x01 (MTU_IS_DETERMINED),
  unsubscribe c93, then subscribe c67. Never read c91 (it never answers
  and an outstanding read wedges the ATT queue of the connection).
- Framing: ``>`` + escaped(content) + ``<`` where content is
  [type:1][seq:1][length:4 BE][payload][checksum:1 = sum(content) & 0xFF].
  Escaping: 0x3C -> 3D 2C, 0x3D -> 3D 2D, 0x3E -> 3D 2E.
  Frame types: 1 = ACK, 7 = DATA_SSH, 39 = LARGE_DATA_SSH.
- ARQ: alternating-bit sequence numbers. A received data frame must be
  ACKed with ``build_ack``; a sent frame is retransmitted (same seq) if
  no ACK arrives. Writes to c66 are chunked (17 bytes at MTU 23) with
  250 ms pacing -- blasting chunks faster corrupts the stream on the bar.
- Payload: [message type: 4 bytes][protobuf body]. Message types:
  GET_STATES 00000100/00000101, NOTIFY_STATES 00000104,
  GET_CAPABILITIES 00000110/00000111, EXEC_COMMAND 00000202/00000203.
"""

from __future__ import annotations

import asyncio
import logging

_LOGGER = logging.getLogger(__name__)

# GATT characteristics (Sony family 5b833xxx-6bc7-4802-8e9a-723ceca4bd8f)
_SUFFIX = "-6bc7-4802-8e9a-723ceca4bd8f"
CHAR_TO_BAR = "5b833c66" + _SUFFIX  # c66: write (us -> bar)
CHAR_FROM_BAR = "5b833c67" + _SUFFIX  # c67: notify (bar -> us)
CHAR_DETERMINE_MTU = "5b833c93" + _SUFFIX  # c93: notify, 0x01 = MTU determined
CHAR_INTERFACE_VERSION = "5b833ca2" + _SUFFIX  # ca2: read, ASCII e.g. "10330"

# Frame types
FRAME_ACK = 1
FRAME_DATA = 7
FRAME_LARGE_DATA = 39

# v0.3.1: cap on unparsed receive bytes held between notifications.
_MAX_RXBUF = 8192
_NEEDS_ACK = {0, 2, 7, 9, 10, 12, 13, 14, 39, 45}

# RPC message types (first 4 payload bytes)
MSG_GET_STATES_REQUEST = bytes([0, 0, 1, 0])
MSG_GET_STATES_RESPONSE = bytes([0, 0, 1, 1])
MSG_NOTIFY_STATES_RESPONSE = bytes([0, 0, 1, 4])
# NOTE: GET_CAPABILITIES (00000110/00000111, see module docstring) is part
# of the protocol surface but no command in this integration sends it, so
# there is intentionally no named constant for it.
MSG_EXEC_COMMAND_REQUEST = bytes([0, 0, 2, 2])
MSG_EXEC_COMMAND_RESPONSE = bytes([0, 0, 2, 3])

# Payloads up to this size use DATA_SSH, larger ones LARGE_DATA_SSH.
_DATA_FRAME_MAX_PAYLOAD = 245

# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------


def escape(data: bytes) -> bytes:
    """Escape frame delimiter bytes inside frame content."""
    out = bytearray()
    for b in data:
        if b == 0x3C:
            out += b"\x3d\x2c"
        elif b == 0x3D:
            out += b"\x3d\x2d"
        elif b == 0x3E:
            out += b"\x3d\x2e"
        else:
            out.append(b)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    """Reverse :func:`escape`."""
    out = bytearray()
    i = 0
    while i < len(data):
        if data[i] == 0x3D:
            i += 1
            out.append(data[i] | 0x10)
        else:
            out.append(data[i])
        i += 1
    return bytes(out)


def build_frame(ftype: int, seq: int, payload: bytes) -> bytes:
    """Build one complete TOB frame (delimiters included)."""
    content = bytes([ftype, seq]) + len(payload).to_bytes(4, "big") + payload
    content += bytes([sum(content) & 0xFF])
    return b">" + escape(content) + b"<"


def build_ack(recv_seq: int) -> bytes:
    """Build the transport ACK frame for a received data frame."""
    # The sequence is one bit in practice, so the ACK carries the
    # opposite value. XOR is identical to 1 - recv_seq for 0/1 and,
    # unlike the subtraction, cannot go out of byte range if a peer
    # sends an out-of-range sequence number (v0.3.1).
    content = bytes([FRAME_ACK, recv_seq ^ 1, 0, 0, 0, 0])
    content += bytes([sum(content) & 0xFF])
    return b">" + content + b"<"


def frame_type_for(payload: bytes) -> int:
    """Pick DATA_SSH vs LARGE_DATA_SSH for a payload."""
    return FRAME_DATA if len(payload) <= _DATA_FRAME_MAX_PAYLOAD else FRAME_LARGE_DATA


# ---------------------------------------------------------------------------
# Minimal protobuf wire helpers (hand-rolled; the device's messages do not
# match the nominal .proto schema, same approach as pybravia-connect).
# ---------------------------------------------------------------------------


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        bits = value & 0x7F
        value >>= 7
        if value:
            out.append(bits | 0x80)
        else:
            out.append(bits)
            return bytes(out)


def _encode_signed_varint(value: int) -> bytes:
    """Encode an int32/int64 as a protobuf varint (sign-extended)."""
    if value < 0:
        value &= (1 << 64) - 1
    return _encode_varint(value)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")
    raise ValueError("truncated varint")


def _to_signed(value: int) -> int:
    """Interpret an unsigned 64-bit varint value as signed."""
    if value >= (1 << 63):
        value -= 1 << 64
    return value


def pb_len_field(field_no: int, payload: bytes) -> bytes:
    """Encode a length-delimited (wire type 2) field."""
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(payload)) + payload


def pb_varint_field(field_no: int, val: int) -> bytes:
    """Encode a varint (wire type 0) field."""
    return _encode_varint(field_no << 3) + _encode_varint(val)


# ---------------------------------------------------------------------------
# RPC body builders
# ---------------------------------------------------------------------------


def build_get_states_body(aliases: list[str]) -> bytes:
    """GET_STATES request body: the alias repeated as field-1 strings.

    Proven on hardware: ["Aa", "Va", "Vb", "Pa"] ->
    0a0241610a0256610a0256620a025061
    """
    return b"".join(pb_len_field(1, alias.encode("utf-8")) for alias in aliases)


def _exec_value_suffix(
    *,
    int_value: int | None = None,
    bool_value: bool | None = None,
    string_value: str | None = None,
) -> bytes:
    """Typed value suffix of an ExecCommand detail (pybravia-connect layout).

    int -> field 4 { field 1: signed varint }
    bool -> field 5 { field 1: varint 0/1 }
    string -> field 6 { field 1: utf-8 string }
    NOTE: field 7 ("any", utf-8 string) exists in the protocol layout but
    no command in this integration uses it, so it is intentionally not
    exposed here.
    """
    given = sum(v is not None for v in (int_value, bool_value, string_value))
    if given != 1:
        raise ValueError("exactly one typed value is required")
    if int_value is not None:
        inner = b"\x08" + _encode_signed_varint(int_value)
        return pb_len_field(4, inner)
    if bool_value is not None:
        inner = b"\x08" + (b"\x01" if bool_value else b"\x00")
        return pb_len_field(5, inner)
    raw = (string_value or "").encode("utf-8")
    inner = pb_len_field(1, raw)
    return pb_len_field(6, inner)


def build_exec_command_body(
    alias: str,
    *,
    int_value: int | None = None,
    bool_value: bool | None = None,
    string_value: str | None = None,
) -> bytes:
    """EXEC_COMMAND request body for one command.

    Layout (proven on hardware for volume): the command detail
    { field 1: alias, field 2 varint: 1 (verb "set"), typed value }
    wrapped once in an outer field 1.

    Volume 13 -> 0a0a0a02566110012202080d
    """
    detail = (
        pb_len_field(1, alias.encode("utf-8"))
        + pb_varint_field(2, 1)
        + _exec_value_suffix(
            int_value=int_value,
            bool_value=bool_value,
            string_value=string_value,
        )
    )
    return pb_len_field(1, detail)


def parse_exec_response(body: bytes) -> bool:
    """An ExecCommand succeeded iff the response body is exactly 08 01."""
    return body == b"\x08\x01"


# ---------------------------------------------------------------------------
# State response parsing (GET_STATES_RESPONSE / NOTIFY_STATES_RESPONSE)
# ---------------------------------------------------------------------------

# Value wrapper field numbers inside a state entry. NOTE: these differ from
# the ExecCommand value fields above -- this asymmetry is real and was
# verified on hardware.
_WRAPPER_INT = 2
_WRAPPER_BOOL = 3
_WRAPPER_STRING = 5
_WRAPPER_ENUM = 6


def _wrapper_value(wrapper: bytes) -> int | str | None:
    """Decode a state value wrapper: { field 1: varint } or { field 1: string }.

    An empty wrapper is proto3's omitted zero -> 0. Returns None if the
    wrapper cannot be understood.
    """
    if not wrapper:
        return 0
    try:
        key, pos = _read_varint(wrapper, 0)
    except ValueError:
        return None
    field, wt = key >> 3, key & 7
    if field != 1:
        return None
    if wt == 0:
        try:
            val, pos = _read_varint(wrapper, pos)
        except ValueError:
            return None
        if pos > len(wrapper):
            return None
        return val
    if wt == 2:
        try:
            ln, pos = _read_varint(wrapper, pos)
        except ValueError:
            return None
        if pos + ln > len(wrapper):
            return None
        raw = wrapper[pos : pos + ln]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


def parse_states_body(body: bytes) -> dict[str, int | bool | str]:
    """Parse a GET_STATES / NOTIFY_STATES response body.

    Body = repeated field-1 entries; each entry =
    { field 1: alias string, <wrapper field>: <wrapper> } where the wrapper
    field selects the type (2=int, 3=bool, 5=string, 6=enum-as-int index).
    Enum values are returned as their integer index; callers map them to
    names via the capability's value list.
    """
    out: dict[str, int | bool | str] = {}
    i = 0
    while i < len(body):
        try:
            key, i = _read_varint(body, i)
        except ValueError:
            break
        field, wt = key >> 3, key & 7
        if wt != 2 or field != 1:
            break
        try:
            ln, i = _read_varint(body, i)
        except ValueError:
            break
        entry = body[i : i + ln]
        if len(entry) != ln:
            break
        i += ln
        parsed = _parse_state_entry(entry)
        if parsed is not None:
            alias, value = parsed
            out[alias] = value
    return out


def _parse_state_entry(entry: bytes) -> tuple[str, int | bool | str] | None:
    alias: str | None = None
    value: int | bool | str | None = None
    j = 0
    while j < len(entry):
        try:
            key, j = _read_varint(entry, j)
        except ValueError:
            return None
        field, wt = key >> 3, key & 7
        if wt == 2:
            try:
                ln, j = _read_varint(entry, j)
            except ValueError:
                return None
            raw = entry[j : j + ln]
            if len(raw) != ln:
                return None
            j += ln
            if field == 1:
                try:
                    alias = raw.decode("utf-8")
                except UnicodeDecodeError:
                    return None
            elif field in (_WRAPPER_INT, _WRAPPER_BOOL, _WRAPPER_STRING, _WRAPPER_ENUM):
                wv = _wrapper_value(raw)
                if wv is None:
                    value = None
                elif field == _WRAPPER_INT:
                    value = _to_signed(int(wv)) if isinstance(wv, int) else wv
                elif field == _WRAPPER_BOOL:
                    value = bool(wv) if isinstance(wv, int) else wv
                else:  # string / enum pass through (enum stays an int index)
                    value = wv
        elif wt == 0:
            try:
                _, j = _read_varint(entry, j)
            except ValueError:
                return None
        else:
            return None
    if alias is None or value is None:
        return None
    return alias, value


# ---------------------------------------------------------------------------
# Transport link (ARQ + framing over the c66/c67 characteristics)
# ---------------------------------------------------------------------------


class TobLink:
    """One TOB session over an established BLE connection.

    ``client`` is any object with an async ``write_gatt_char`` compatible
    with bleak's. Ported from the hardware-proven probe implementation.
    """

    def __init__(self, client, chunk_size: int = 17) -> None:
        self._client = client
        self._chunk = chunk_size
        self._send_seq = 0
        self._last_recv_seq = 0xFF
        self._rxbuf = bytearray()
        self._ack_event = asyncio.Event()
        self._write_lock = asyncio.Lock()
        # In-flight ACK writes. Tasks are kept referenced here so a
        # fire-and-forget ACK cannot be garbage-collected mid-write;
        # each task removes itself (and logs any failure) on completion.
        self._ack_tasks: set[asyncio.Task[None]] = set()
        # Queue of (msg_type, body) for complete data messages.
        # v0.3.1: bounded, so a peer that floods notifications cannot
        # grow memory without limit; overflow drops the newest frame.
        self.messages: asyncio.Queue[tuple[bytes, bytes]] = asyncio.Queue(
            maxsize=128
        )

    def _ack_task_done(self, task: asyncio.Task[None]) -> None:
        """Drop a finished ACK write from the tracked set; log failures."""
        self._ack_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            _LOGGER.debug("TOB ACK write failed: %r", exc)

    async def _write_c66(self, data: bytes) -> None:
        """Write raw bytes to c66, chunked with the proven 250 ms pacing."""
        for off in range(0, len(data), self._chunk):
            part = data[off : off + self._chunk]
            async with self._write_lock:
                await self._client.write_gatt_char(CHAR_TO_BAR, part, response=False)
            if off + self._chunk < len(data):
                await asyncio.sleep(0.25)

    async def send_frame_and_wait_ack(
        self, ftype: int, payload: bytes, timeout: float = 8.0, retries: int = 2
    ) -> bool:
        """Send one frame; retransmit (same seq) while no ACK arrives.

        Returns False when every attempt timed out. Callers must treat a
        False result as a possibly wedged device stack: tear the
        connection down and re-establish it instead of retrying in place.
        """
        frame = build_frame(ftype, self._send_seq, payload)
        for attempt in range(retries + 1):
            self._ack_event.clear()
            _LOGGER.debug(
                "TOB tx frame type=%s seq=%s attempt=%s len=%s",
                ftype,
                self._send_seq,
                attempt,
                len(payload),
            )
            await self._write_c66(frame)
            try:
                await asyncio.wait_for(self._ack_event.wait(), timeout)
                return True
            except asyncio.TimeoutError:
                _LOGGER.debug("TOB ack timeout (attempt %s)", attempt)
        return False

    async def send_message(self, msg_type: bytes, body: bytes) -> bool:
        """Send one RPC message (type + body); True when transport-ACKed."""
        payload = msg_type + body
        return await self.send_frame_and_wait_ack(frame_type_for(payload), payload)

    def feed(self, data: bytes) -> None:
        """Feed raw c67 notification bytes into the frame parser."""
        self._rxbuf += data
        # v0.3.1: a peer that never sends the closing delimiter must
        # not grow the buffer without limit. Real frames are far
        # below this cap; on overflow the partial data is dropped and
        # parsing resynchronises on the next frame.
        if len(self._rxbuf) > _MAX_RXBUF:
            _LOGGER.debug(
                "TOB receive buffer overflow (%d bytes), dropping",
                len(self._rxbuf),
            )
            self._rxbuf.clear()
            return
        while True:
            try:
                start = self._rxbuf.index(0x3E)
            except ValueError:
                self._rxbuf.clear()
                return
            try:
                end = self._rxbuf.index(0x3C, start + 1)
            except ValueError:
                if start > 0:
                    del self._rxbuf[:start]
                return
            raw = bytes(self._rxbuf[start + 1 : end])
            del self._rxbuf[: end + 1]
            # v0.3.1: feed() runs inside the BLE notification
            # callback; a parser error on one frame must not escape
            # into the Bluetooth stack or stop later frames.
            try:
                self._handle_frame(raw)
            except Exception:  # noqa: BLE001 - drop the bad frame
                _LOGGER.debug("TOB frame handling failed, dropping frame")

    def _handle_frame(self, raw_escaped: bytes) -> None:
        try:
            content = unescape(raw_escaped)
        except Exception:  # noqa: BLE001 - malformed frame, drop it
            _LOGGER.debug("TOB unescape failed: %s", raw_escaped.hex())
            return
        if len(content) < 7:
            return
        if (sum(content[:-1]) & 0xFF) != content[-1]:
            _LOGGER.debug("TOB checksum mismatch, ignoring frame")
            return
        ftype, seq = content[0], content[1]
        plen = int.from_bytes(content[2:6], "big")
        # v0.3.1: the declared length must match the frame exactly
        # ([type][seq][length][payload][checksum]); a mismatch means
        # the frame is corrupt even if the checksum happened to pass.
        if len(content) != 6 + plen + 1:
            _LOGGER.debug(
                "TOB frame length mismatch (declared %d, actual %d), ignoring",
                plen,
                len(content) - 7,
            )
            return
        payload = content[6 : 6 + plen]
        if ftype == FRAME_ACK:
            if seq != self._send_seq:
                _LOGGER.debug(
                    "TOB ack seq=%s (expected %s)", seq, self._send_seq
                )
                self._send_seq = seq
                self._ack_event.set()
            return
        if ftype in _NEEDS_ACK:
            ack = build_ack(seq)
            task = asyncio.get_running_loop().create_task(self._write_c66(ack))
            self._ack_tasks.add(task)
            task.add_done_callback(self._ack_task_done)
        if ftype in (FRAME_DATA, FRAME_LARGE_DATA):
            if seq == self._last_recv_seq:
                _LOGGER.debug("TOB duplicate seq=%s, not delivered", seq)
                return
            self._last_recv_seq = seq
            if len(payload) < 4:
                return
            msg_type, body = payload[:4], payload[4:]
            try:
                self.messages.put_nowait((msg_type, body))
            except asyncio.QueueFull:
                _LOGGER.debug("TOB message queue full, dropping message")
