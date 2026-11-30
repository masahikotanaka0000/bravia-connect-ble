"""Pure advertisement-matching helpers for BRAVIA Connect BLE.

Kept free of Home Assistant imports so the logic can be unit-checked
standalone (see tools/test_matching.py). The functions operate on
duck-typed service-info objects exposing the same attributes as
habluetooth's BluetoothServiceInfoBleak: ``address``, ``name``,
``rssi``, ``time`` and ``advertisement`` (with ``service_uuids`` and
``manufacturer_data``).

Why identity is the name, not the address: the soundbar advertises
with a rotating private address (observed: three different addresses
within ~30 minutes, rotating on connection events too), while the
user-set device name in the advertisement ("LE_<room name>") is stable
across rotations. HA's Bluetooth history is keyed by address and keeps
answering for rotated-away addresses, so an address can never be the
identity of this device.
"""

from __future__ import annotations

try:  # package context (inside Home Assistant)
    from .const import LOCAL_NAME_PREFIX, MANUFACTURER_ID, SERVICE_UUID
except ImportError:  # standalone context (tools/test_matching.py)
    from const import LOCAL_NAME_PREFIX, MANUFACTURER_ID, SERVICE_UUID

# A prefix relation shorter than this is too weak to identify one bar:
# the bare platform prefix "LE_" alone must never count as a match.
_MIN_PREFIX_MATCH = 4


def normalize_name(name: str | None) -> str:
    """Normalize a device name for comparison."""
    return (name or "").strip()


def canonical_name(name: str | None) -> str:
    """Canonical form of a device name: normalized, with one leading
    platform prefix ("LE_") stripped.

    The same bar is seen both as "LE_<room>" and as the bare "<room>"
    (the task's field report lists both full forms), so identity
    comparisons and the config-entry unique id use this canonical
    form. A *truncation* cannot be canonicalized from its string alone
    -- that axis is covered by prefix matching (names_match /
    names_refer_to_same_bar), not by this function.
    """
    normalized = normalize_name(name)
    if normalized.startswith(LOCAL_NAME_PREFIX):
        normalized = normalized[len(LOCAL_NAME_PREFIX) :].strip()
    return normalized


def names_match(stored: str | None, advertised: str | None) -> bool:
    """Return True if two device names plausibly name the same device.

    Advertised names can be truncated to fit the advertisement packet,
    so equality OR a prefix relation in either direction counts as a
    match (after stripping). The shorter side must be at least
    _MIN_PREFIX_MATCH characters long.
    """
    a = normalize_name(stored)
    b = normalize_name(advertised)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= _MIN_PREFIX_MATCH and longer.startswith(shorter)


def advertisement_matches(service_uuids, manufacturer_data) -> bool:
    """Return True if an advertisement carries the full platform
    fingerprint: the fd82 service UUID and Sony manufacturer id 301."""
    uuids = {str(u).lower() for u in service_uuids or ()}
    return SERVICE_UUID in uuids and MANUFACTURER_ID in (manufacturer_data or {})


def is_soundbar_advertisement(service_uuids, manufacturer_data, name) -> bool:
    """Looser discovery-time check (config flow): fd82 present, plus
    either the Sony manufacturer id or the platform name prefix."""
    uuids = {str(u).lower() for u in service_uuids or ()}
    if SERVICE_UUID not in uuids:
        return False
    return MANUFACTURER_ID in (manufacturer_data or {}) or normalize_name(
        name
    ).startswith(LOCAL_NAME_PREFIX)


def advertised_name_unusable(name: str | None, address: str | None) -> bool:
    """Return True if an advertised name carries no identity.

    The bar does not always put its local name in the advertisements
    HA merges: after a phone-app session (and in Bluetooth-input
    mode) the merged record's name is missing, and habluetooth then
    reports the device ADDRESS as the name (seen live 2026-11-21:
    discovery cards titled "AA:BB:CC:DD:EE:04 (AA:BB:CC:DD:EE:04)").
    Such a "name" must never be matched against, stored, or used as
    an identity -- it changes at every address rotation.
    """
    normalized = normalize_name(name)
    if not normalized:
        return True
    if address:
        candidate = normalized.upper()
        target = address.strip().upper()
        if candidate == target:
            return True
        # Same check with separators removed, in case the stack ever
        # renders the address without colons.
        if candidate.replace(":", "").replace("-", "") == target.replace(
            ":", ""
        ).replace("-", ""):
            return True
    return False


def usable_stored_name(name: str | None) -> str | None:
    """Return the stored name if it can be matched against live
    advertisements, else None.

    Names captured at setup come from the advertisement itself and
    start with the platform prefix. Anything else (e.g. the
    DEFAULT_NAME placeholder used when discovery had no name) cannot
    be matched against advertisements and counts as missing.
    """
    normalized = normalize_name(name)
    if normalized.startswith(LOCAL_NAME_PREFIX):
        return normalized
    return None


def unique_id_for_name(name: str | None) -> str | None:
    """Stable config-entry unique id derived from the device name.

    The bar rotates its BLE address every few minutes, so the address
    cannot identify it; the user-set name from the advertisement is
    stable across rotations, so the same bar yields the same unique id
    at any address. The id is the *canonical* name (platform prefix
    stripped), so the "LE_<room>" and bare "<room>" sightings of one
    bar share one id. Truncation variants ("LE_リビン…" for
    "LE_リビングルーム") necessarily yield a different id -- a
    truncation cannot be canonicalized from its string alone -- which
    is why the config flow additionally scans existing entries with
    names_refer_to_same_bar before creating a new one (v0.2.1).
    Returns None when no usable name exists.
    """
    return canonical_name(name) or None


# Canonical prefix matches shorter than this are too weak to identify
# one bar (the canonical form has no "LE_" padding to count on).
_MIN_CANONICAL_PREFIX_MATCH = 3


def names_refer_to_same_bar(stored: str | None, candidate: str | None) -> bool:
    """Return True if two name variants plausibly name the same bar.

    This is the config flow's duplicate test (v0.2.1). It accepts:
    - a raw names_match (covers truncation variants that keep the
      platform prefix, e.g. stored "LE_リビングルーム" vs candidate
      "LE_リビン"), and
    - canonical equality or a canonical prefix relation of at least
      _MIN_CANONICAL_PREFIX_MATCH characters (covers the bare full
      form "リビングルーム" against either prefixed variant).
    """
    if names_match(stored, candidate):
        return True
    a = canonical_name(stored)
    b = canonical_name(candidate)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= _MIN_CANONICAL_PREFIX_MATCH and longer.startswith(shorter)


def fuller_name(current: str | None, candidate: str | None) -> str | None:
    """Return the name variant to keep as the stored name.

    Used when an existing entry meets a new sighting of (presumably)
    the same bar: the fuller, less-truncated variant wins, so a stored
    name captured from a truncated advertisement is upgraded when the
    full name is seen, and a full stored name is never downgraded to a
    truncation. "Fuller" is judged on the canonical forms; on a
    canonical tie the prefix-carrying raw form wins (the hub's
    matching expects it). Unrelated names keep the current one --
    identity, once established, is not swapped on a stranger's say-so.
    Returns None only when both sides are empty.
    """
    cur = normalize_name(current)
    cand = normalize_name(candidate)
    if not cand:
        return cur or None
    if not cur:
        return cand
    if cand == cur:
        return cur
    canon_cur = canonical_name(cur)
    canon_cand = canonical_name(cand)
    if canon_cand == canon_cur:
        if cand.startswith(LOCAL_NAME_PREFIX) and not cur.startswith(
            LOCAL_NAME_PREFIX
        ):
            return cand
        return cur
    if len(canon_cand) > len(canon_cur) and canon_cand.startswith(canon_cur):
        return cand
    # Current is fuller, or the names are unrelated: keep current.
    return cur


def _freshness_key(info):
    return (
        getattr(info, "time", 0.0) or 0.0,
        getattr(info, "rssi", -999) or -999,
    )


def find_soundbar_with_tier(service_infos, stored_name: str | None):
    """Pick the service info that is our soundbar, plus the match tier.

    Returns ``(info, tier)``, or ``(None, 0)`` when nothing matches.

    All tiers require the full advertisement fingerprint (fd82
    service UUID + Sony manufacturer id 301). They differ in how the
    name is used:

    - Tier 1: the advertised name refers to the same bar as the
      stored name (variant-tolerant, see names_refer_to_same_bar).
    - Tier 2: the advertised name is unusable -- missing, or the
      address itself (see advertised_name_unusable). The bar
      advertises like this after a phone-app session and in
      Bluetooth-input mode, and v0.2.0's name-only matching then
      never reconnected (field failure, 2026-11-21). The fd82 + 301
      fingerprint is specific to this soundbar platform, so it is
      accepted on its own.
    - Tier 3: the stored name is unusable; accept any fingerprinted
      device whose name carries the platform prefix.

    A candidate whose advertised name is usable but names a
    DIFFERENT bar is rejected at every tier. Within the best
    available tier, the freshest advertisement wins (highest
    ``time``, then highest ``rssi``), so a stale history entry for
    the same bar at its previous address never beats the live one.
    """
    stored = usable_stored_name(stored_name)
    tiers: dict[int, list] = {1: [], 2: [], 3: []}
    for info in service_infos:
        adv = info.advertisement
        if not advertisement_matches(adv.service_uuids, adv.manufacturer_data):
            continue
        adv_name = getattr(info, "name", None)
        if stored is not None and names_refer_to_same_bar(stored, adv_name):
            tiers[1].append(info)
        elif advertised_name_unusable(adv_name, getattr(info, "address", None)):
            tiers[2].append(info)
        elif stored is None and normalize_name(adv_name).startswith(
            LOCAL_NAME_PREFIX
        ):
            tiers[3].append(info)
        # Otherwise: a usable name that is not our bar -- rejected.
    for tier in (1, 2, 3):
        if tiers[tier]:
            return max(tiers[tier], key=_freshness_key), tier
    return None, 0


def find_soundbar(service_infos, stored_name: str | None):
    """Pick the service info that is our soundbar, or None.

    Tiered matching -- see find_soundbar_with_tier.
    """
    match, _tier = find_soundbar_with_tier(service_infos, stored_name)
    return match
