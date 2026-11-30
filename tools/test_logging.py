#!/usr/bin/env python3
"""Reconnect-failure logging checks for bravia_connect_ble (v0.2.2).

Background (2026-11-21 field failure): after the BRAVIA Connect app
was used to pair a PC, Home Assistant never reconnected to the HT-B600
-- entities stayed unavailable for 30+ minutes, a reload did not help,
and the normal log showed only the two "custom integration" warnings.
The hub logged every connect/serve failure at DEBUG level only, so the
cause was invisible without enabling debug logging and downloading a
log file (a multi-step flow the user found hard: copy/paste from the
remote session does not work for them).

v0.2.2's fix, exercised here through the real _connection_loop with
stubbed HA/bleak imports (hub.py cannot be imported standalone):

  - the FIRST consecutive failure logs at WARNING, with the error type
    and message plus whether the bar is visible in Bluetooth discovery
    (True = bar is advertising, handshake is failing; False = bar is
    not advertising at all);
  - failures 2..9 stay at DEBUG (no log spam while retrying);
  - every 10th consecutive failure logs at WARNING again;
  - a success resets the counter, so a later failure warns again;
  - a failing discovery check reports None instead of breaking the loop.

Run:  python3 tools/test_logging.py
Exit code 0 = every check passed.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "bravia_connect_ble"

FAILURES: list[str] = []


def check(name: str, actual, expected) -> None:
    if actual == expected:
        print(f"  PASS: {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL: {name}: expected {expected!r}, got {actual!r}")


# -- stub the HA / bleak imports hub.py needs, before importing it -------
def _stub_module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


DISCOVERED: list = []
DISCOVERY_ERROR: Exception | None = None


def _fake_discovered_service_info(_hass):
    if DISCOVERY_ERROR is not None:
        raise DISCOVERY_ERROR
    return list(DISCOVERED)


class _FakeBleakClient:
    pass


_stub_module("bleak", BleakClient=_FakeBleakClient)
_stub_module(
    "bleak_retry_connector",
    BleakClientWithServiceCache=_FakeBleakClient,
    establish_connection=None,
)
_stub_module("homeassistant")
_stub_module("homeassistant.components")
_stub_module(
    "homeassistant.components.bluetooth",
    async_ble_device_from_address=lambda _hass, _addr: None,
    async_discovered_service_info=_fake_discovered_service_info,
)
_stub_module("homeassistant.core", HomeAssistant=object)

pkg = types.ModuleType("bravia_connect_ble")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["bravia_connect_ble"] = pkg

import bravia_connect_ble.hub as hub_mod  # noqa: E402
from bravia_connect_ble.const import MANUFACTURER_ID, SERVICE_UUID  # noqa: E402

hub_mod._BACKOFF_INITIAL = 0.01
hub_mod._BACKOFF_MAX = 0.01

BAR = SimpleNamespace(
    address="AA:BB:CC:DD:EE:05",
    name="LE_リビングルーム",
    rssi=-60,
    time=100.0,
    advertisement=SimpleNamespace(
        service_uuids=[SERVICE_UUID], manufacturer_data={MANUFACTURER_ID: b"\x00"}
    ),
)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


async def _run_loop(hub, serve) -> list[logging.LogRecord]:
    hub._serve_once = serve  # type: ignore[method-assign]
    logger = logging.getLogger("bravia_connect_ble.hub")
    capture = _Capture()
    logger.addHandler(capture)
    logger.setLevel(logging.DEBUG)
    try:
        await hub._connection_loop()
    finally:
        logger.removeHandler(capture)
    return capture.records


def _warnings(records):
    return [r for r in records if r.levelno == logging.WARNING]


def _debugs(records):
    return [r for r in records if r.levelno == logging.DEBUG]


def _make_hub() -> hub_mod.BraviaConnectBleHub:
    return hub_mod.BraviaConnectBleHub(
        hass=object(), address="AA:BB:CC:DD:EE:05", name="LE_リビングルーム"
    )


async def _case_first_failure_warns_then_debug() -> None:
    print("case: first failure warns, next failures stay debug (bar advertising)")
    DISCOVERED.clear()
    DISCOVERED.append(BAR)
    hub = _make_hub()
    calls = {"n": 0}

    async def serve():
        calls["n"] += 1
        if calls["n"] >= 5:
            hub._stop_event.set()
        raise RuntimeError("boom")

    records = await _run_loop(hub, serve)
    warns = _warnings(records)
    check("5 failures -> 1 warning", len(warns), 1)
    check("5 failures -> 4 debug lines", len(_debugs(records)), 4)
    check("warning names the bar", "LE_リビングルーム" in warns[0].getMessage(), True)
    check("warning says bar seen in discovery", "bar seen in Bluetooth discovery: True" in warns[0].getMessage(), True)
    check("warning carries the error type", "RuntimeError: boom" in warns[0].getMessage(), True)


async def _case_tenth_failure_warns_again() -> None:
    print("case: 10th consecutive failure warns again")
    DISCOVERED.clear()
    hub = _make_hub()
    calls = {"n": 0}

    async def serve():
        calls["n"] += 1
        if calls["n"] >= 10:
            hub._stop_event.set()
        raise ConnectionError("refused")

    records = await _run_loop(hub, serve)
    warns = _warnings(records)
    check("10 failures -> 2 warnings", len(warns), 2)
    check("2nd warning counts 10 attempts", "10 consecutive attempt(s)" in warns[1].getMessage(), True)


async def _case_success_resets_counter() -> None:
    print("case: a success resets the counter, next failure warns again")
    DISCOVERED.clear()
    hub = _make_hub()
    calls = {"n": 0}

    async def serve():
        calls["n"] += 1
        if calls["n"] == 2:
            return  # success: resets failures to 0
        if calls["n"] >= 3:
            hub._stop_event.set()
        raise RuntimeError("boom")

    records = await _run_loop(hub, serve)
    check("fail, success, fail -> 2 warnings", len(_warnings(records)), 2)


async def _case_bar_not_advertising() -> None:
    print("case: bar absent from discovery is reported as False")
    DISCOVERED.clear()
    hub = _make_hub()

    async def serve():
        hub._stop_event.set()
        raise hub_mod.TobError("soundbar not present in the Bluetooth stack")

    records = await _run_loop(hub, serve)
    warns = _warnings(records)
    check("1 warning", len(warns), 1)
    check(
        "warning says bar NOT seen in discovery",
        "bar seen in Bluetooth discovery: False" in warns[0].getMessage(),
        True,
    )


async def _case_discovery_check_fails() -> None:
    print("case: discovery check itself failing reports None, loop survives")
    global DISCOVERY_ERROR
    DISCOVERY_ERROR = RuntimeError("bluetooth stack busy")
    hub = _make_hub()
    calls = {"n": 0}

    async def serve():
        calls["n"] += 1
        if calls["n"] >= 2:
            hub._stop_event.set()
        raise RuntimeError("boom")

    try:
        records = await _run_loop(hub, serve)
    finally:
        DISCOVERY_ERROR = None
    warns = _warnings(records)
    check("1 warning despite discovery error", len(warns), 1)
    check(
        "warning reports discovery as None",
        "bar seen in Bluetooth discovery: None" in warns[0].getMessage(),
        True,
    )
    check("loop ran both attempts", calls["n"], 2)


async def main() -> int:
    await _case_first_failure_warns_then_debug()
    await _case_tenth_failure_warns_again()
    await _case_success_resets_counter()
    await _case_bar_not_advertising()
    await _case_discovery_check_fails()
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) FAILED: {FAILURES}")
        return 1
    print("\nAll logging checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
