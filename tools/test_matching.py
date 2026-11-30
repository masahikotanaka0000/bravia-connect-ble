#!/usr/bin/env python3
"""Unit-style checks for the bravia_connect_ble identity matching.

Background (2026-11-21 incident): the HT-B600 rotates its BLE private
address every few minutes. v0.1.0 keyed everything by address, so
after a rotation the hub never reconnected and every re-discovery
created a duplicate config entry. v0.2.0 identifies the bar by its
advertisement fingerprint + device name instead (see matching.py).

These checks use fake service-info objects shaped like habluetooth's
BluetoothServiceInfoBleak (address / name / rssi / time /
advertisement.{service_uuids, manufacturer_data} / device) and prove:

  (a) resolution finds the bar at its NEW address after a rotation,
      preferring the freshest advertisement over a stale history
      entry for the same bar at its previous address;
  (b) resolution ignores non-matching devices;
  (c) the config-flow unique id for the same bar (same name) is
      identical at any address -- the dedupe property.

Run:  python3 tools/test_matching.py
Exit code 0 = every check passed.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "custom_components" / "bravia_connect_ble")
)

import matching  # noqa: E402

FAILURES: list[str] = []

FD82 = "0000fd82-0000-1000-8000-00805f9b34fb"
OTHER_UUID = "0000fe9a-0000-1000-8000-00805f9b34fb"
SONY = 301
ROOM = "LE_リビングルーム"
ADDR_OLD = "AA:BB:CC:DD:EE:01"  # example addresses
ADDR_NEW = "AA:BB:CC:DD:EE:02"
ADDR_THIRD = "AA:BB:CC:DD:EE:03"


def check(name: str, actual, expected) -> None:
    ok = actual == expected
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"      expected: {expected!r}")
        print(f"      actual:   {actual!r}")
        FAILURES.append(name)


class FakeAdvertisement:
    def __init__(self, service_uuids, manufacturer_ids) -> None:
        self.service_uuids = list(service_uuids)
        self.manufacturer_data = {mid: b"\x01\x02" for mid in manufacturer_ids}


class FakeServiceInfo:
    """Duck-typed BluetoothServiceInfoBleak."""

    def __init__(
        self,
        address: str,
        name: str | None,
        rssi: int = -70,
        time: float = 0.0,
        uuids=(FD82,),
        mfr=(SONY,),
    ) -> None:
        self.address = address
        self.name = name
        self.rssi = rssi
        self.time = time
        self.advertisement = FakeAdvertisement(uuids, mfr)
        self.device = f"BLEDevice({address})"


def bar(address: str, time: float, rssi: int = -70, name: str | None = ROOM):
    return FakeServiceInfo(address, name, rssi=rssi, time=time)


# --- (a) resolution after rotation ------------------------------------------

# The incident scenario: HA history holds the bar at its OLD address
# (stale advertisement, strong recorded RSSI) AND at its NEW address
# (fresh advertisement, weaker RSSI). The fresh one must win.
stale = bar(ADDR_OLD, time=100.0, rssi=-40)
live = bar(ADDR_NEW, time=250.0, rssi=-85)
found = matching.find_soundbar([stale, live], ROOM)
check("(a) rotation: freshest address wins", found.address if found else None, ADDR_NEW)

# Only the new address is in the discovered set.
found = matching.find_soundbar([live], ROOM)
check("(a) rotation: found at new address", found.address if found else None, ADDR_NEW)

# A third rotation: three sightings, newest time wins.
found = matching.find_soundbar(
    [bar(ADDR_OLD, time=100.0), bar(ADDR_NEW, time=200.0), bar(ADDR_THIRD, time=300.0)],
    ROOM,
)
check("(a) rotation: third address wins", found.address if found else None, ADDR_THIRD)

# Truncated advertised name (advertisement packet space) still matches
# the full stored name, and vice versa.
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0, name="LE_リビング")], ROOM)
check("(a) truncated advertised name matches", found is not None, True)
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0)], "LE_リビング")
check("(a) truncated stored name matches", found is not None, True)

# --- (b) non-matching devices are ignored ------------------------------------

# Another room's bar: full fingerprint but a different name.
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0, name="LE_ベッドルーム")], ROOM)
check("(b) different room name ignored", found, None)

# Same name but no fd82 service UUID.
no_uuid = FakeServiceInfo(ADDR_NEW, ROOM, time=10.0, uuids=(OTHER_UUID,))
check("(b) missing fd82 ignored", matching.find_soundbar([no_uuid], ROOM), None)

# Same name and fd82 but a different manufacturer id.
no_sony = FakeServiceInfo(ADDR_NEW, ROOM, time=10.0, mfr=(76,))
check("(b) wrong manufacturer ignored", matching.find_soundbar([no_sony], ROOM), None)

# A bare "LE_" advertisement name is too weak to identify the bar.
bare = bar(ADDR_NEW, time=10.0, name="LE_")
check("(b) bare LE_ name ignored", matching.find_soundbar([bare], ROOM), None)
check("(b) names_match rejects bare prefix", matching.names_match(ROOM, "LE_"), False)

# Fallback mode (no usable stored name): any fd82 + Sony device whose
# name starts with the platform prefix matches; other names do not.
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0, name="LE_寝室")], None)
check("(b) fallback: LE_ name matches", found is not None, True)
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0, name="HT-B600")], None)
check("(b) fallback: non-LE_ name ignored", found, None)
found = matching.find_soundbar([bar(ADDR_NEW, time=10.0, name="LE_寝室")], "HT-B600")
check("(b) fallback: placeholder stored name", found is not None, True)

# Empty discovered set.
check("(b) no devices -> None", matching.find_soundbar([], ROOM), None)

# --- (c) config-flow unique id is address-independent -------------------------

uid_a = matching.unique_id_for_name(ROOM)
uid_b = matching.unique_id_for_name(ROOM)  # same bar, seen at another address
check("(c) unique id stable for same name", uid_a == uid_b and uid_a is not None, True)
check(
    "(c) unique id ignores surrounding whitespace",
    matching.unique_id_for_name(f"  {ROOM} "),
    uid_a,
)
check(
    "(c) different name -> different unique id",
    matching.unique_id_for_name("LE_ベッドルーム") != uid_a,
    True,
)
check("(c) missing name -> None", matching.unique_id_for_name(None), None)
check("(c) empty name -> None", matching.unique_id_for_name("  "), None)

# v0.2.1: the unique id is the canonical name (platform prefix
# stripped), so the prefixed and bare full forms of one bar share an
# id. A truncation necessarily yields a different id -- the config
# flow's prefix scan (tools/test_dedupe.py) covers that axis.
check(
    "(c) canonical uid strips LE_ prefix",
    matching.unique_id_for_name(ROOM),
    "リビングルーム",
)
check(
    "(c) bare full form shares the uid",
    matching.unique_id_for_name("リビングルーム"),
    matching.unique_id_for_name(ROOM),
)
check(
    "(c) truncation has a different uid (scan covers it)",
    matching.unique_id_for_name("LE_リビン") != matching.unique_id_for_name(ROOM),
    True,
)

# names_match basics.
check("(c) names_match equality", matching.names_match(ROOM, ROOM), True)
check("(c) names_match mismatch", matching.names_match(ROOM, "LE_ベッドルーム"), False)
check("(c) names_match empty", matching.names_match(ROOM, None), False)


# --- (d) v0.2.2: nameless advertisements (tiered matching) -------------------
#
# Field failure 2026-11-21 (evening): after a phone-app session the
# bar's advertisements, as HA merges them, carry NO local name --
# habluetooth reports the address itself as the name (the discovery
# cards literally showed "AA:BB:CC:DD:EE:04 (AA:BB:CC:DD:EE:04)").
# v0.2.0/v0.2.1 matching required a name match, so the hub never
# reconnected. Tier 2 accepts the fd82 + Sony fingerprint alone when
# the advertised name is unusable.

# advertised_name_unusable basics.
check("(d) unusable: None name", matching.advertised_name_unusable(None, ADDR_NEW), True)
check("(d) unusable: empty name", matching.advertised_name_unusable("  ", ADDR_NEW), True)
check(
    "(d) unusable: name is the address",
    matching.advertised_name_unusable(ADDR_NEW, ADDR_NEW),
    True,
)
check(
    "(d) unusable: name is the address, lowercased",
    matching.advertised_name_unusable(ADDR_NEW.lower(), ADDR_NEW),
    True,
)
check("(d) usable: real name", matching.advertised_name_unusable(ROOM, ADDR_NEW), False)
check(
    "(d) usable: truncated name",
    matching.advertised_name_unusable("LE_リビン", ADDR_NEW),
    False,
)

# (d-a) Advertisement with no name at all -> tier 2 match.
found, tier = matching.find_soundbar_with_tier([bar(ADDR_NEW, time=10.0, name=None)], ROOM)
check("(d) nameless advertisement matches", found.address if found else None, ADDR_NEW)
check("(d) nameless advertisement is tier 2", tier, 2)

# (d-b) Advertisement whose "name" is its own address -> tier 2 match.
found, tier = matching.find_soundbar_with_tier(
    [bar(ADDR_NEW, time=10.0, name=ADDR_NEW)], ROOM
)
check("(d) address-as-name matches", found.address if found else None, ADDR_NEW)
check("(d) address-as-name is tier 2", tier, 2)

# (d-c) A usable but non-matching name is still rejected (tier 0).
found, tier = matching.find_soundbar_with_tier(
    [bar(ADDR_NEW, time=10.0, name="LE_ベッドルーム")], ROOM
)
check("(d) different named bar rejected", (found, tier), (None, 0))

# (d-d) A name-matching sighting beats a FRESHER nameless sighting:
# tier 1 wins over tier 2 regardless of freshness.
named_old = bar(ADDR_OLD, time=100.0, name=ROOM)
nameless_fresh = bar(ADDR_NEW, time=300.0, name=None)
found, tier = matching.find_soundbar_with_tier([nameless_fresh, named_old], ROOM)
check("(d) tier 1 beats fresher tier 2", found.address if found else None, ADDR_OLD)
check("(d) tier 1 reported", tier, 1)

# (d-e) Two nameless fingerprinted candidates -> freshest wins.
first = bar(ADDR_OLD, time=100.0, name=None)
second = bar(ADDR_NEW, time=200.0, name=ADDR_NEW)
found, tier = matching.find_soundbar_with_tier([first, second], ROOM)
check("(d) two nameless: freshest wins", found.address if found else None, ADDR_NEW)
check("(d) two nameless: tier 2", tier, 2)

# A nameless sighting of a DIFFERENT platform (no fd82 / no Sony)
# still does not match.
alien = FakeServiceInfo(ADDR_NEW, None, time=10.0, uuids=(OTHER_UUID,), mfr=(76,))
found, tier = matching.find_soundbar_with_tier([alien], ROOM)
check("(d) nameless non-soundbar rejected", (found, tier), (None, 0))


def main() -> int:
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) FAILED")
        return 1
    print("\nAll matching checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
