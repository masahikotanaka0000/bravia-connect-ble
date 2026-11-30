#!/usr/bin/env python3
"""Byte-level self-checks for the bravia_connect_ble TOB protocol code.

The expected bytes below are ground truth captured from a real HT-B600
during the protocol probes (2026-11-21):

- GetStates request/response: getstates3_20261121_112750.log,
  resp_a-alias-f1.bin
- ExecCommand volume=13 (accepted by the bar, response 0801):
  exec2_20261121_115603.log

Run:  python3 tools/check_frames.py
Exit code 0 = every check passed.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "custom_components" / "bravia_connect_ble")
)

import tob  # noqa: E402

FAILURES: list[str] = []


def check(name: str, actual, expected) -> None:
    ok = actual == expected
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"      expected: {expected!r}")
        print(f"      actual:   {actual!r}")
        FAILURES.append(name)


# --- Ground truth -----------------------------------------------------------

CORE_ALIASES = ["Aa", "Va", "Vb", "Pa"]
GET_STATES_BODY = bytes.fromhex("0a0241610a0256610a0256620a025061")
GET_STATES_FRAME_SEQ0 = bytes.fromhex(
    "3e070000000014000001000a0241610a0256610a0256620a0250610e3c"
)
GET_STATES_FRAME_SEQ1 = bytes.fromhex(
    "3e070100000014000001000a0241610a0256610a0256620a0250610f3c"
)
EMPTY_GET_STATES_FRAME_SEQ0 = bytes.fromhex("3e070000000004000001000c3c")
EXEC_VOLUME13_BODY = bytes.fromhex("0a0a0a02566110012202080d")
EXEC_VOLUME13_FRAME_SEQ0 = bytes.fromhex(
    "3e070000000010000002020a0a0a02566110012202080d3d2c3c"
)
# Captured GET_STATES_RESPONSE body: power ON, volume 15, mute off, input tv.
GET_STATES_RESPONSE_BODY = bytes.fromhex(
    "0a080a0241611a0208010a080a0256611202080f0a060a0256621a000a060a0250613200"
)
# Captured NOTIFY_STATES_RESPONSE body after the accepted volume=13 command.
NOTIFY_VOLUME13_BODY = bytes.fromhex("0a080a0256611202080d")
# The bar's transport ACK for a frame with seq 0 (from phase 3 logs).
DEVICE_ACK_SEQ0 = bytes.fromhex("3e010100000000023c")


def body_checks() -> None:
    body = tob.build_get_states_body(CORE_ALIASES)
    check("GetStates body (Aa,Va,Vb,Pa)", body, GET_STATES_BODY)

    payload = tob.MSG_GET_STATES_REQUEST + body
    check(
        "GetStates frame seq=0",
        tob.build_frame(tob.frame_type_for(payload), 0, payload),
        GET_STATES_FRAME_SEQ0,
    )
    check(
        "GetStates frame seq=1",
        tob.build_frame(tob.frame_type_for(payload), 1, payload),
        GET_STATES_FRAME_SEQ1,
    )
    empty_payload = tob.MSG_GET_STATES_REQUEST
    check(
        "Empty GetStates frame seq=0",
        tob.build_frame(tob.frame_type_for(empty_payload), 0, empty_payload),
        EMPTY_GET_STATES_FRAME_SEQ0,
    )

    exec_body = tob.build_exec_command_body("Va", int_value=13)
    check("ExecCommand volume=13 body", exec_body, EXEC_VOLUME13_BODY)
    exec_payload = tob.MSG_EXEC_COMMAND_REQUEST + exec_body
    check(
        "ExecCommand volume=13 frame seq=0",
        tob.build_frame(tob.frame_type_for(exec_payload), 0, exec_payload),
        EXEC_VOLUME13_FRAME_SEQ0,
    )
    check("Exec response 0801 is success", tob.parse_exec_response(b"\x08\x01"), True)
    check("Exec response empty is failure", tob.parse_exec_response(b""), False)

    states = tob.parse_states_body(GET_STATES_RESPONSE_BODY)
    check(
        "Parse captured GetStates response",
        states,
        {"Aa": True, "Va": 15, "Vb": False, "Pa": 0},
    )
    notify = tob.parse_states_body(NOTIFY_VOLUME13_BODY)
    check("Parse captured notify (Va=13)", notify, {"Va": 13})


def construction_spot_checks() -> None:
    """Constructions without hardware ground truth: printed for eyeballing
    and checked for internal consistency only."""
    samples = {
        "power on": tob.build_exec_command_body("Aa", bool_value=True),
        "power off": tob.build_exec_command_body("Aa", bool_value=False),
        "mute on": tob.build_exec_command_body("Vb", bool_value=True),
        "source bluetooth": tob.build_exec_command_body("Pa", string_value="bluetooth"),
        "subwoofer -3": tob.build_exec_command_body("Vd", int_value=-3),
        "night mode on": tob.build_exec_command_body("Se", bool_value=True),
    }
    for name, body in samples.items():
        print(f"INFO  {name}: {body.hex()}")
    # Signed round trip: a state entry for Vd = -3 must parse back to -3.
    wrapper = b"\x08" + tob._encode_signed_varint(-3)
    entry = tob.pb_len_field(1, tob.pb_len_field(1, b"Vd") + tob.pb_len_field(2, wrapper))
    check("Parse subwoofer -3 state entry", tob.parse_states_body(entry), {"Vd": -3})
    # _wrapper_value length checks (OpenCode cleanup): a truncated varint
    # or an over-declared string length must drop the entry, not crash
    # or return a truncated value.
    bad_varint = tob.pb_len_field(
        1, tob.pb_len_field(1, b"Vd") + tob.pb_len_field(2, b"\x08\x80")
    )
    check("Truncated varint wrapper dropped", tob.parse_states_body(bad_varint), {})
    bad_string = tob.pb_len_field(
        1, tob.pb_len_field(1, b"Pa") + tob.pb_len_field(5, b"\x0a\x05ab")
    )
    check("Over-declared string wrapper dropped", tob.parse_states_body(bad_string), {})
    good_string = tob.pb_len_field(
        1, tob.pb_len_field(1, b"Pa") + tob.pb_len_field(5, b"\x0a\x02hi")
    )
    check("Valid string wrapper parses", tob.parse_states_body(good_string), {"Pa": "hi"})


class _FakeClient:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    async def write_gatt_char(self, uuid, data, response=False):  # noqa: ANN001, ANN202
        self.writes.append(bytes(data))


async def link_checks() -> None:
    client = _FakeClient()
    link = tob.TobLink(client)

    # Device ACK for our seq-0 frame must release the ACK waiter.
    link.feed(DEVICE_ACK_SEQ0)
    check("Device ACK sets ack event", link._ack_event.is_set(), True)
    check("Device ACK advances send seq", link._send_seq, 1)

    # A complete inbound data frame must be delivered and ACKed.
    payload = tob.MSG_GET_STATES_RESPONSE + GET_STATES_RESPONSE_BODY
    frame = tob.build_frame(tob.FRAME_DATA, 0, payload)
    # Deliver in two chunks, like real notifications.
    mid = len(frame) // 2
    link.feed(frame[:mid])
    link.feed(frame[mid:])
    await asyncio.sleep(0.1)
    check("Inbound frame queued", link.messages.qsize(), 1)
    if link.messages.qsize():
        msg_type, body = link.messages.get_nowait()
        check("Inbound message type", msg_type, tob.MSG_GET_STATES_RESPONSE)
        check("Inbound message body", body, GET_STATES_RESPONSE_BODY)
    check(
        "ACK written back to c66",
        client.writes[-1] if client.writes else None,
        DEVICE_ACK_SEQ0,
    )
    # A retransmitted duplicate (same seq) must not be delivered twice.
    link.feed(frame)
    await asyncio.sleep(0.1)
    check("Duplicate frame suppressed", link.messages.qsize(), 0)


def main() -> int:
    body_checks()
    construction_spot_checks()
    asyncio.run(link_checks())
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) FAILED")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
