#!/usr/bin/env python3
"""Simulated config-flow dedupe checks for bravia_connect_ble (v0.2.1).

Background (2026-11-21 field failure): v0.2.0 derived the config
entry unique id from the RAW advertised name. The HT-B600 advertises
name variants -- full "LE_リビングルーム" (sometimes the bare
"リビングルーム") and a TRUNCATED "LE_リビン…" -- so a discovery
carrying the truncated variant produced a different unique id than
the existing full-name entry, the flow created a SECOND entry for
the same physical bar, and the two hubs fought over the single BLE
connection.

v0.2.1's defence, exercised here through the same matching functions
the flow calls (config_flow._configured_entry_for_name /
_refresh_existing_entry are thin HA wrappers over these):

  flow_decision(existing_stored_names, candidate_name)
      -> ("abort", refreshed_name) if an existing entry's stored name
         variant-matches the candidate (names_refer_to_same_bar);
         the stored name after refresh is fuller_name(stored,
         candidate) -- fuller wins, never a downgrade.
      -> ("create", canonical unique id) otherwise.

Cases: both truncation directions abort/update, the bare full form
aborts, a genuinely different bar is allowed, weak fragments refuse.

Run:  python3 tools/test_dedupe.py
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

FULL = "LE_リビングルーム"
BARE_FULL = "リビングルーム"
TRUNCATED = "LE_リビン"
OTHER_BAR = "LE_ベッドルーム"


def check(name: str, actual, expected) -> None:
    ok = actual == expected
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"      expected: {expected!r}")
        print(f"      actual:   {actual!r}")
        FAILURES.append(name)


def flow_decision(existing_stored_names, candidate_name):
    """Mirror of the config flow's pre-create decision (v0.2.1)."""
    for stored in existing_stored_names:
        if matching.names_refer_to_same_bar(stored, candidate_name):
            return ("abort", matching.fuller_name(stored, candidate_name))
    return ("create", matching.unique_id_for_name(candidate_name))


# --- the field failure, both directions -------------------------------------

# Entry exists under the FULL name; discovery arrives TRUNCATED.
# v0.2.0 created a duplicate here. Now: abort, stored name stays full.
check(
    "full entry + truncated discovery -> abort, name kept",
    flow_decision([FULL], TRUNCATED),
    ("abort", FULL),
)

# The surviving live entry was created under the TRUNCATED name;
# discovery arrives with the FULL name. Abort, and the stored name
# upgrades to the fuller variant.
check(
    "truncated entry + full discovery -> abort, name upgraded",
    flow_decision([TRUNCATED], FULL),
    ("abort", FULL),
)

# Truncated entry + truncated discovery (same variant): abort, no change.
check(
    "truncated entry + truncated discovery -> abort",
    flow_decision([TRUNCATED], TRUNCATED),
    ("abort", TRUNCATED),
)

# --- prefix-less full form ----------------------------------------------------

# Full entry (prefixed) + bare full discovery: canonical equality.
check(
    "prefixed entry + bare full discovery -> abort",
    flow_decision([FULL], BARE_FULL),
    ("abort", FULL),
)

# Truncated entry + bare full discovery: canonical prefix relation.
check(
    "truncated entry + bare full discovery -> abort, upgrade",
    flow_decision([TRUNCATED], BARE_FULL),
    ("abort", BARE_FULL),
)

# Bare full entry + prefixed full discovery: the prefix-carrying form
# is preferred on the canonical tie.
check(
    "bare entry + prefixed full discovery -> abort, prefix form kept",
    flow_decision([BARE_FULL], FULL),
    ("abort", FULL),
)

# --- a genuinely different bar is allowed --------------------------------------

check(
    "different bar -> create with its canonical uid",
    flow_decision([FULL], OTHER_BAR),
    ("create", "ベッドルーム"),
)
check(
    "no entries -> create",
    flow_decision([], FULL),
    ("create", "リビングルーム"),
)

# --- weak / missing names never abort ------------------------------------------

check(
    "bare LE_ candidate -> create (too weak to claim a match)",
    flow_decision([FULL], "LE_"),
    ("create", None),
)
check(
    "missing candidate name -> create",
    flow_decision([FULL], None),
    ("create", None),
)
check(
    "entry without a stored name -> create",
    flow_decision([None], FULL),
    ("create", "リビングルーム"),
)

# --- fuller_name contract -------------------------------------------------------

check("fuller: never downgrades", matching.fuller_name(FULL, TRUNCATED), FULL)
check("fuller: upgrades truncation", matching.fuller_name(TRUNCATED, FULL), FULL)
check("fuller: candidate empty keeps current", matching.fuller_name(FULL, None), FULL)
check("fuller: current empty takes candidate", matching.fuller_name(None, FULL), FULL)
check("fuller: both empty -> None", matching.fuller_name(None, "  "), None)
check(
    "fuller: unrelated name keeps current",
    matching.fuller_name(FULL, OTHER_BAR),
    FULL,
)
check(
    "names_refer_to_same_bar: unrelated -> False",
    matching.names_refer_to_same_bar(FULL, OTHER_BAR),
    False,
)


def main() -> int:
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) FAILED")
        return 1
    print("\nAll dedupe checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
