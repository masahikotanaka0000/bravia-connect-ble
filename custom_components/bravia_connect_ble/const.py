"""Constants for the BRAVIA Connect BLE integration."""

from __future__ import annotations

DOMAIN = "bravia_connect_ble"

# Discovery fingerprints of the soundbar's BLE advertisement.
SERVICE_UUID = "0000fd82-0000-1000-8000-00805f9b34fb"
MANUFACTURER_ID = 301  # Sony Corporation (0x012D)
LOCAL_NAME_PREFIX = "LE_"

CONF_ADDRESS = "address"
CONF_NAME = "name"

DEFAULT_NAME = "HT-B600"

# Capability aliases (from the device's GetCapabilities surface).
ALIAS_POWER = "Aa"  # power, bool
ALIAS_VOLUME = "Va"  # volume, int 0..100
ALIAS_MUTE = "Vb"  # mute, bool
ALIAS_SOURCE = "Pa"  # playback_control.function, enum-as-int
ALIAS_SUBWOOFER_VOLUME = "Vd"  # sound_setting.volume.subwoofer, int -10..10
ALIAS_NIGHT_MODE = "Se"  # sound_setting.night_mode, bool
ALIAS_PAIRING_MODE = "Bb"  # bluetooth_setting.pairing_mode, enum-as-int
ALIAS_PAIRING_STATUS = "Bp0a"  # bluetooth_setting.pairing_a2dp_0.status
ALIAS_PAIRING_RESULT = "Bp0b"  # bluetooth_setting.pairing_a2dp_0.result

STATE_ALIASES = [
    ALIAS_POWER,
    ALIAS_VOLUME,
    ALIAS_MUTE,
    ALIAS_SOURCE,
    ALIAS_SUBWOOFER_VOLUME,
    ALIAS_NIGHT_MODE,
    ALIAS_PAIRING_MODE,
    ALIAS_PAIRING_STATUS,
    ALIAS_PAIRING_RESULT,
]

# playback_control.function enum values, in index order.
SOURCES = ["tv", "bluetooth", "usb"]

# bluetooth_setting.pairing_mode enum values, in index order.
PAIRING_MODES = ["pairing", "off"]

# bluetooth_setting.pairing_a2dp_0.status / .result enum values.
PAIRING_STATUSES = ["connected", "connecting", "notconnected"]
PAIRING_RESULTS = ["success", "failed"]

SUBWOOFER_MIN = -10
SUBWOOFER_MAX = 10
