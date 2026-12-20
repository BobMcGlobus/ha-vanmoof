# VanMoof S3/X3 — Home Assistant integration

<!-- ha-marketplace:exclude-start -->
[![Validate](https://github.com/BobMcGlobus/ha-vanmoof/actions/workflows/validate.yml/badge.svg)](https://github.com/BobMcGlobus/ha-vanmoof/actions/workflows/validate.yml)
[![hacs](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![release](https://img.shields.io/github/v/release/BobMcGlobus/ha-vanmoof)](https://github.com/BobMcGlobus/ha-vanmoof/releases)
<!-- ha-marketplace:exclude-end -->

A **standalone** custom integration for the VanMoof S3/X3, talking to the
bike directly over BLE from Home Assistant — no Pi bridge, no MQTT layer.

It exposes:

- `sensor.*` — battery %, odometer (km, total_increasing), current speed (km/h),
  current gear, plus diagnostics: module (anti-theft) battery %, frame number
- `lock.*` — the bike's digital lock (lock / unlock). After an unlock, roll the
  bike a little so the lock pin releases; until then it shows as *unlocking*.
- `binary_sensor.*` — **In range**: passive presence from BLE advertisements
  (any adapter/proxy), so it flips off shortly after the bike leaves range —
  handy for arrival and departure / theft automations, independent of polling.
  **Charging**: on while the main battery is charging. **Problem**: on when the
  bike reports an error.

- `button.*` — **Refresh**: forces an immediate poll instead of waiting for the
  interval (stays pressable even when the bike is currently unavailable).
  **Bell**: rings the bell/horn (opens a BLE session, so a few seconds' delay).
- `select.*` — **Assist level** (0-4), **Light** (auto / always on / off),
  **Bell tone** (bell / sonar / party / foghorn).

Device info carries the frame number (serial), model, and firmware version.

The **poll interval** is adjustable per bike (integration → *Configure*).

Under the hood it wraps a vendored slice of
[`pymoof`](https://github.com/quantsini/pymoof) and uses Home Assistant's own
Bluetooth stack (`bleak-retry-connector`), so the connection is routed
automatically through the **local adapter or any ESPHome Bluetooth proxy** that
can currently reach the bike. Setup can pull the encryption key straight from
your VanMoof account; after that it's fully local.

Translations: English, German, Dutch.

## Screenshots

![VanMoof device page in Home Assistant](docs/device.png)

## Supported hardware

- ✅ **VanMoof S3 / X3** — supported and tested on real S3 hardware.
- ❔ **Other bikes:** the S3/X3 BLE protocol (via pymoof) is the only one
  implemented. SX1/SX2 and "Smart" S1/S2 are recognised over the air but *not*
  supported by pymoof; S5 / A5 use a different, unsupported protocol. Adding a
  model means adding a second BLE client — contributions welcome, but there's no
  untested "support" claimed here.

---

## Install

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=BobMcGlobus&repository=ha-vanmoof&category=integration)

**Marketplace (Home Assistant 2026.11 and newer)**
Click the badge above and install *VanMoof S3/X3*. If your Home Assistant
doesn't know the repository yet, it offers to add it first.

**HACS (Home Assistant before 2026.11)**
1. HACS → ⋮ → *Custom repositories* → add `https://github.com/BobMcGlobus/ha-vanmoof`, category *Integration*.
2. Install *VanMoof S3/X3*, restart HA.

**Manual**
Copy `custom_components/vanmoof/` into `<config>/custom_components/`, restart HA.
<!-- ha-marketplace:exclude-end -->

Requires Home Assistant 2025.3 or newer (2026.3 or newer for the icon).

Then: *Settings → Devices & Services → Add Integration → VanMoof*, and pick one
of the two setup paths below.

---

## Setup: getting the encryption key + user key id

The integration needs two values per bike, an `encryptionKey` and a `userKeyId`.
It only needs them **once, at setup** — afterwards everything runs over Bluetooth
and the cloud is never contacted again.

The config flow offers two ways to supply them.

### 1. Log in with your VanMoof account

Convenient when it works: choose *"Log in with my VanMoof account"*, enter your
VanMoof email + password, pick the bike, and the keys are fetched for you.
Credentials are used once and not stored.

Be aware this depends on VanMoof's legacy `v8` API, which is visibly decaying
since the company changed hands (Lavoie). Its old host, `my.vanmoof.com/api/v8`,
no longer resolves at all; since **v0.16.3** the integration uses
`api.vanmoof-api.com/v8`, which serves the same API from VanMoof's own backend
(thanks [@computerd36](https://github.com/computerd36),
[#2](https://github.com/BobMcGlobus/ha-vanmoof/pull/2)). Older versions can't
log in anymore.

The API is also known to return a **stale bike list** — a recently added bike
missing while removed ones still appear — and at least one user got an **empty
list** from it, while the web account shows the correct bikes
([#1](https://github.com/BobMcGlobus/ha-vanmoof/issues/1)). Other key-export
tools reading the same `getCustomerData` endpoint are affected identically, so
reaching for a second one won't help. The newer web portal
(`www.vanmoof.com/my-vanmoof/…`) does list bikes correctly, but as far as I can
tell it doesn't expose the encryption keys at all, so it isn't a replacement.

**Already set up bikes are not affected by any of this.** Their keys live in the
config entry, and nothing re-fetches them.

### 2. Enter the key manually

The path that doesn't depend on VanMoof's servers, and the one to use if the
account login can't see your bike. Choose *"Enter the encryption key manually"*,
pick the bike from the nearby-device list (or paste its MAC), then enter the
`encryptionKey` (hex) and `userKeyId` (int), however you obtained them.

If your bike is missing from the account API, the key has to come from somewhere
else — note that
[`chwdt/vanmoof-tools`](https://github.com/chwdt/vanmoof-tools) is a
firmware-level reverse-engineering toolkit (dumping/patching bike firmware), not
a ready-made key exporter. If you know of a working way to read the key off an
S3 over BLE, please open an issue; it would make this integration a lot more
future-proof.

### Either way

The bike must be **in Bluetooth range and awake** during setup: the MAC stored in
your VanMoof account is *not* the address the bike advertises on, so the
integration connects using the address it actually sees over the air. Easiest
path is to let **auto-discovery** find an in-range bike and then supply the key.
A bike that's out of range (e.g. in the cellar) can't be set up until it's nearby.

---

## Status & known rough edges

Verified on real S3 hardware: account login, auto-discovery, connect →
authenticate → read, and the battery / odometer / speed sensors + lock entity.

Writes, checked on a real S3 by setting each value and watching the bike:

| Control | Checked |
|---|---|
| Lock | ✅ |
| Unlock | not yet (did nothing before 0.18.0, see below) |
| Light (auto / always on / off) | ✅ |
| Assist level | ✅ |
| Bell button | ✅ |
| Bell tone | ✅ |

The light values (0 auto, 1 always on, 2 off) are the same ones
[VanMoofKit](https://github.com/SvenTiigi/VanMoofKit) uses. Versions before
0.18.0 had them mixed up: *On* actually switched the light off.

Versions before 0.18.0 also sent the wrong value to unlock (0, which only wakes
the bike, instead of 2).

Known rough edges:

- **The bike must be in range and awake when you add it** — the MAC in your
  VanMoof account is *not* the BLE address it advertises on, so the integration
  uses the address it actually sees over the air. Afterwards the entry loads even
  when the bike is away (entities show unavailable; presence and Refresh work).
- **It's a single-connection device.** If the phone app (or anything else) holds
  the connection, Home Assistant can't get in. After a lot of connect churn the
  bike's module can also get stuck — symptoms are GATT `error=14 Unlikely error`
  or `error=133` on every poll. The integration clears its service cache and
  retries automatically; if it stays stuck, wake/ride the bike or power-cycle it
  (and restart the ESPHome proxy if you use one).
- **A wrong key and a sleeping bike look alike over Bluetooth.** Both make the
  reads after the handshake fail. So the integration only asks you to
  re-authenticate a key that has **never worked**: one you entered by hand, after
  five such failures in a row before its first successful poll. A key from your
  VanMoof account, or one that has completed a poll once, is never questioned
  again, also not after a restart
  ([#3](https://github.com/BobMcGlobus/ha-vanmoof/issues/3)). If the prompt
  does show up for a key you know is right, wake the bike and press Refresh
  before replacing anything.
- **Active ESPHome proxies**: an ESP32-S3/C3 is noticeably flakier than a classic
  ESP32 for *active* (connectable) proxying.
- **Icon needs HA ≥ 2026.3** — the integration ships its own brand images
  (`custom_components/vanmoof/brand/`); older HA shows a placeholder.

---

## Distance per day / week / month / year

The `distance` sensor is the bike's lifetime odometer (a `total_increasing`
total). To get *distance today / this week / month / year*, use Home Assistant's
built-in **Utility Meter** helper on it — that's the idiomatic, robust way
(handles cycle resets, restarts, and time zones for you; no template sensors to
maintain). The odometer keeps its last value when the bike is out of range, so
the meters don't get gaps.

**UI:** *Settings → Devices & Services → Helpers → + Create Helper → Utility
Meter* → input `sensor.<bike>_distance`, pick a reset cycle (Daily), create.
Repeat for Weekly, Monthly, Yearly.

**YAML** (`configuration.yaml`):

```yaml
utility_meter:
  vanmoof_distance_today:
    source: sensor.es3_f88a_distance   # your odometer entity
    cycle: daily
  vanmoof_distance_week:
    source: sensor.es3_f88a_distance
    cycle: weekly
  vanmoof_distance_month:
    source: sensor.es3_f88a_distance
    cycle: monthly
  vanmoof_distance_year:
    source: sensor.es3_f88a_distance
    cycle: yearly
```

Weekly resets Monday, monthly/yearly on the 1st by default (tunable per meter).

---

## Design notes / known trade-offs

- **Connect-per-poll.** Every 5 min: connect → `authenticate()` → read →
  disconnect. Politer to the bike than a persistent link (doesn't block the
  phone app, doesn't hold the radio), at the cost of a few seconds per cycle.
  If you want faster lock response or live speed, switch to a persistent
  connection + GATT notifications and drop the poll — the coordinator's
  `_with_client` is the single place to change.
- **`authenticate()` fails silently.** pymoof's `authenticate()` returns even
  with a bad key; the reads after it are what fail, and they fail the same way
  when the bike is asleep or the proxy is flaky. Hence the rule above: only a
  key that has never completed a poll can trigger reauth, and the entry stores
  a fingerprint of the key once it has (so the proof survives restarts).
- **`pymoof` is vendored, not a requirement.** The published `pymoof` pins
  `bleak<0.15` and `cryptography<37`, which conflict with Home Assistant's own
  (much newer) versions — installing it makes HA's requirement step fail (a
  *"config flow could not be loaded: 500"*). So the small runtime slice of
  pymoof (SX3 client, GATT profile, BLE helpers) lives under
  `pymoof_vendor/` (MIT, upstream quantsini/pymoof) and uses HA's own `bleak`
  and `cryptography`. Nothing is pip-installed. To refresh it, re-copy those
  files from upstream and re-point the two package-internal imports.
- **Availability is automatic.** When the bike is out of range, the poll fails
  and all entities go `unavailable` via `CoordinatorEntity`. No extra code.
- **Idempotent setup.** `unique_id` is the MAC. Consider `get_frame_number()`
  (no auth needed) as a stabler unique id, and to validate the connection
  inside the config flow before creating the entry.
