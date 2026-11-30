# BRAVIA Connect BLE

A Home Assistant custom integration that controls Sony soundbars speaking
the **BRAVIA Connect "Tandem Over Ble"** protocol directly over Bluetooth
Low Energy — no cloud, no phone app, no registration or sign-in required
(the device accepts state reads and commands from an unpaired central).

## Supported models

This integration is for the **Bluetooth-only** BRAVIA Connect models, which
have no network control interface. For Wi-Fi/Ethernet models use the
existing integrations instead: the BRAVIA Theatre Quad / Bar 8 / Bar 9 are
covered by the `bravia-quad-homeassistant` custom integration, and older
network models by Home Assistant's built-in Sony Songpal integration.

| Model | Status |
| --- | --- |
| Sony HT-B600 (BRAVIA Theatre Bar 6) | ✅ Confirmed on real hardware |
| Other BRAVIA Connect BLE soundbars | Untested — discovery matches the platform's advertisement fingerprint, so they may work |

## Features

- `media_player` entity: power on/off, volume (0–100), mute, input source
  (`tv` / `bluetooth` / `usb`)
- `number` entity: subwoofer volume (−10…+10)
- `switch` entity: night mode
- `switch` entity: Bluetooth pairing mode — start Bluetooth audio pairing
  from Home Assistant (for example to connect a PC); the switch exposes
  the A2DP connection status and result as attributes
- State is pushed by the device (change notifications), with a periodic
  refresh as a fallback — `local_push`
- UI setup via Bluetooth discovery or the integrations page (config flow)

## Requirements

- Home Assistant with the built-in **Bluetooth** integration and a
  **local Bluetooth adapter** (a proxy/remote adapter cannot open GATT
  connections to the soundbar; an active connection is required)
- The soundbar within range of that adapter
- No pairing/bonding and no Sony account are needed

## Installation

### Marketplace / HACS (custom repository)

On Home Assistant 2026.11 and later, HACS is built in as the
**Marketplace**:

1. Settings → Marketplace → ⋮ → Custom repositories
2. Add this repository's URL as an **Integration**
3. Install **BRAVIA Connect BLE**, then restart Home Assistant

On Home Assistant 2026.10 and earlier, use HACS instead:

1. HACS → Integrations → ⋮ → Custom repositories
2. Add this repository's URL as an **Integration**
3. Install **BRAVIA Connect BLE**, then restart Home Assistant

### Manual

1. Copy `custom_components/bravia_connect_ble/` into your Home Assistant
   `config/custom_components/` directory
2. Restart Home Assistant

## Configuration

The soundbar should be discovered automatically (Settings → Devices &
Services). If not, add it manually: **Add Integration → BRAVIA Connect
BLE** and pick it from the discovered list (or enter its current
Bluetooth address).

## Security notes

- **The soundbar accepts BLE control without pairing or
  authentication.** That is how the device is designed: any Bluetooth
  central within range can read state and send commands while the
  soundbar is not already connected. This integration cannot add
  authentication the device does not support, so use it in a trusted
  physical environment.
- **The pairing-mode switch makes the soundbar connectable** for
  Bluetooth audio pairing. It switches off automatically after a
  successful pairing, but do not leave it on, and do not turn it on
  from automations that might trigger unexpectedly.
- **Identification is by advertisement, not cryptography.** The
  integration recognises the soundbar by its advertised name and
  fingerprint (service UUID + Sony manufacturer id). A nearby device
  spoofing the same advertisement could be mistaken for the soundbar;
  no secrets are exchanged, so the impact is limited to wrong state
  or control of the spoofed session.
- **The soundbar's name is advertised in plaintext** (for example a
  room name), as with any BLE device.
- **Logs may contain the soundbar's name and Bluetooth address.**
  Mask them before posting logs to a public issue.

## How it works

The soundbar exposes Sony's "Tandem Over Ble" pipe (GATT service
`5b833e25…`, characteristics c66/c67) carrying a small RPC protocol
(GetStates / ExecCommand). This integration speaks that protocol over a
persistent BLE connection managed by Home Assistant's Bluetooth stack,
using `bleak-retry-connector`. The protocol was reverse engineered from
the BRAVIA Connect app and verified against real hardware; command and
state encodings follow the community findings published in
`pybravia-connect` (for the Wi-Fi models) where the transports share the
same message definitions.

## Known limitations

- **One BLE central at a time.** The soundbar accepts a single BLE
  control connection. If the BRAVIA Connect phone app connects, it
  preempts this integration (its entities go unavailable); when the app
  is closed, the integration reconnects automatically within seconds
  and picks up any changes made in the app (verified 2026-11-28).
- **Rotating addresses.** The soundbar advertises with rotating private
  addresses (they can change every few minutes). The integration
  identifies the soundbar by its advertisement fingerprint (service
  UUID `0000fd82…`, Sony manufacturer id) plus its device name, and
  re-resolves the current address on every reconnect, so rotations are
  followed automatically. Because the name is the identity, renaming
  the soundbar in the Sony app requires removing and re-adding this
  integration.
- **Name variants / no duplicates.** The advertised name itself varies:
  alongside the full name it also appears in a shortened (truncated)
  form. Discoveries under a shortened name variant are recognized as
  the same soundbar — the setup flow refuses to create a duplicate
  entry and just refreshes the existing one. If a discovery card
  appears for a soundbar you already added, you can simply ignore it.
- **Nameless advertisements.** After the phone app has been used (and
  in Bluetooth-input mode) the soundbar may advertise with no name at
  all. The integration then identifies it by its advertisement
  fingerprint alone and reconnects as usual; a nameless discovery
  never creates an entry.
- **Power-on from standby over BLE** is implemented per the protocol
  definition but is not hardware-verified on its own; power-on via the
  TV (HDMI CEC) is verified. Volume/mute/input, subwoofer and night
  mode sets, and state reads are all verified on hardware (2026-11-28).
- **Subwoofer read-back can be overwritten while the TV is on.** With
  the TV on and the input set to `tv`, a subwoofer value set from Home
  Assistant occasionally reverts to the TV-side value within seconds
  (observed intermittently on 2026-11-28; the set itself does take
  effect audibly). Read the value back a few seconds after setting it
  to confirm it held.
- The device's writable-value-length characteristic never answers reads
  on this model; the integration intentionally never reads it.
- If the soundbar's Bluetooth stack ever wedges (no response), power
  cycling the soundbar restores it; the integration reconnects on its own
  after any timeout.

## 日本語

Sony HT-B600（BRAVIA Theatre Bar 6）を、BRAVIA Connect アプリの BLE
制御プロトコル（Tandem Over Ble）で Home Assistant から直接操作する
カスタム統合です。クラウド・スマホアプリ・登録手続きは不要です。

- 対象は Bluetooth のみの BRAVIA Connect 機種です。Wi-Fi／有線LAN 機種
  （Theatre Quad、Bar 8／9 など）は既存の bravia-quad-homeassistant、
  旧ネットワーク機種は HA 公式の Sony Songpal 統合を使ってください
- 対応確認済み：HT-B600（実機検証済み）
- 必須：HA の Bluetooth 統合＋ローカル Bluetooth アダプタ
- エンティティ：メディアプレーヤー（電源・音量・ミュート・入力）、
  サブウーファー音量（number）、ナイトモード（switch）、
  Bluetoothペアリングモード（switch、HAからペアリング開始が可能）
- 制限：TV が ON で入力が tv のとき、HA から設定したサブウーファーの
  読み戻し値が TV 側の値に時々上書きされます（設定自体は効きます。
  数秒置いて読み直して確認してください）。スマホアプリが接続すると
  HA 側は切断されますが、アプリを閉じると数秒で自動再接続し、
  アプリでの変更も引き継がれます（2026-11-28 実機検証済み）
- 制限：BLE セントラルは同時に1つだけです。HA が接続している間、
  スマホアプリからは接続できません。バーはアドレスをローテーション
  しますが、統合は広告の指紋とデバイス名で同一のバーを再発見し、
  回転に自動で追従します。ただし Sony アプリでバー名を変更した
  場合は、統合を削除して追加し直してください（名前が同一性の
  基準のため）。
- 広告名には短縮形（切捨て）などの表記ゆれがありますが、短縮名で
  発見されても同一のバーと判定され、重複エントリは作られません。
  追加済みのバーの発見カードが表示された場合は、そのまま無視して
  かまいません（セットアップフロー側でも重複は拒否されます）。
- スマホアプリを使った後や Bluetooth 入力のときなど、バーが名前を
  載せずに広告することがあります。その場合も統合は広告の指紋だけ
  で同一のバーと判定して再接続します。名前なしの発見でエントリが
  作られることはありません。

インストールは Marketplace（Home Assistant 2026.11 以降）／HACS の
カスタムリポジトリ、または
`custom_components/bravia_connect_ble/` を config にコピーして再起動。
設定は Bluetooth 自動発見、または統合の追加画面から行います。

セキュリティ上の前提：バーは未ペアリングの相手からの BLE 制御を
受け付ける設計です（機器側の仕様で、統合では変えられません）。
電波の届く範囲の第三者が接続できるため、信頼できる物理環境で
使ってください。ペアリングモードは成功後に自動で切れますが、
付けっぱなしにしないでください。ログにはバーの名前と Bluetooth
アドレスが含まれることがあるので、公開の場に貼る時は伏せて
ください。

## License

MIT — see [LICENSE](LICENSE). Protocol knowledge is shared for
interoperability; no Sony code or assets are included.
