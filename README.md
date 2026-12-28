<img src="https://raw.githubusercontent.com/ha-whit3y/jugbow-ha/main/custom_components/jugbow/brand/logo.png" alt="Dog Collar Remote" width="360">

# Jugbow Dog Collar Remote for Home Assistant

Control **Jugbow DT-612** dog-training collars (beep, vibrate, shock) from
Home Assistant, through a small DIY 433 MHz transmitter: a Seeed XIAO
ESP32-S3 plus a 433 MHz radio module, running ESPHome. Four radio chips are
supported: CC1101, SX1276/77/78 (e.g. Ra-02), SX1262/1268 and SX1231 (RFM69).

This repository has three parts:

| Part | Folder | What it is |
|---|---|---|
| Integration | `custom_components/jugbow/` | The transmitter is the integration; **each collar is its own entry** under it, with its own safety limits |
| Card | `custom_components/jugbow/frontend/` | A remote-style dashboard card, installed automatically with the integration |
| Firmware | `esphome/` | The ESPHome configuration for the transmitter: a shared core plus one package per radio chip |
| Hardware | `docs/` | Wiring diagrams for the transmitter ([below](#hardware)) |

## How it works

```
 Dashboard card ──► jugbow.press / release / stop ──► integration (limits) ──►
 ESPHome API action ──► ESP32-S3 + radio ──► 433.62 MHz ──► collar

 Jugbow remote pressed nearby ──► "Heard packet" ──► "New collar found" in HA
```

* **The transmitter** is one integration entry. It points at the ESPHome
  device that has the radio.
* **Each collar** is a sub-entry: a name, the remote ID and channel it obeys,
  and its own **safety limits** (allow shock, max shock level, longest hold).
  The limits are enforced by the integration before anything is sent; the
  firmware keeps only the protocol's own maximums as a last safety net.
* **Adding a collar**: on the integration page, select **Auto-add from remote**
  and press a button on the collar's remote near the transmitter; the remote
  ID and channel are filled in for you. (**Add collar** lets you type them
  instead, and a remote pressed near the transmitter at any other time shows
  up as *Discovered* on the Integrations page.)
* **Holding a button works like the real remote**: press = one packet, hold =
  keeps repeating until you let go (or until the collar's longest-hold limit).

## Hardware

You build the transmitter yourself: an ESP32-S3 board, one 433 MHz radio
module and about 15 minutes of soldering.

### Choosing a radio

ESPHome sets the radio when the firmware is built, so you pick yours on one
line of the device YAML ([Install](#1-firmware-esphome)). Use a module made
for **433 MHz**: most of these chips are also sold in 868/915 MHz versions.

| Radio package | Chip | Example modules | Status |
|---|---|---|---|
| `radio-cc1101` | TI CC1101 | Ebyte E07-M1101D | Tested with the collars |
| `radio-sx127x` | Semtech SX1276 / 77 / 78 | Ai-Thinker Ra-01, Ra-02; HopeRF RFM96 / RFM98 | Not tested yet |
| `radio-sx126x` | Semtech SX1262 / 1268 | Ebyte E22-400M series, Heltec SX1262 boards | Not tested yet |
| `radio-sx1231` | Semtech SX1231 | HopeRF RFM69W / CW / HW / HCW | Not tested yet |

The SX chips send the collar's long wake-up preamble and its full 4-byte
sync word themselves, and transmit at up to +17 dBm (the CC1101 manages about
+10). The CC1101 is the one proven with real collars so far.

### Wiring

Every radio uses the same SPI pins on a Seeed XIAO ESP32-S3; only the control
lines differ. Wire by the **names printed on your module**: pin order differs
between boards.

| XIAO pin | GPIO | CC1101 | SX127x (Ra-02) | SX126x | SX1231 (RFM69) |
|---|---|---|---|---|---|
| GND | — | GND | GND | GND | GND |
| 3V3 | — | VCC | 3.3V | VCC | 3.3V |
| D8 | GPIO7 | SCK | SCK | SCK | SCK |
| D9 | GPIO8 | MISO (GDO1) | MISO | MISO | MISO |
| D10 | GPIO9 | MOSI | MOSI | MOSI | MOSI |
| D1 | GPIO2 | CSN | NSS | NSS | NSS |
| D0 | GPIO1 | GDO0 | DIO0 | DIO1 | DIO0 |
| D2 | GPIO3 | — | RST | NRST | RESET |
| D3 | GPIO4 | GDO2 (unused) | DIO2 (unused) | **BUSY** | — |

**3.3 V only** on every module: 5 V destroys them. On the XIAO the 5V pin sits
right next to GND and 3V3, so double-check that wire.

**CC1101 (Ebyte E07-M1101D)**: the header is two rows of four.

![Wiring diagram: XIAO ESP32-S3 to CC1101](https://raw.githubusercontent.com/ha-whit3y/jugbow-ha/main/docs/wiring.png)

**SX127x (Ra-02 on its blue breakout board)**: SPI on the top row; power, RST
and DIO0 on the bottom row.

![Wiring diagram: XIAO ESP32-S3 to Ra-02](https://raw.githubusercontent.com/ha-whit3y/jugbow-ha/main/docs/wiring-sx127x-ra02.png)

Module notes:

* **Ra-02 / RFM9x**: the antenna socket is a tiny u.FL. Use a 433 MHz u.FL
  antenna or a u.FL-to-SMA pigtail.
* **SX126x**: check your module's datasheet for two settings, both
  substitutions in your device YAML. `radio_tcxo_voltage` is usually `1_8V`
  (most modules clock the chip from a TCXO powered by DIO3), or `NONE` with a
  plain crystal. `radio_rf_switch` is `true` if DIO2 drives the antenna
  switch; modules with separate TXEN / RXEN pins need those driven too.
* **RFM69**: the high-power HW / HCW versions transmit on PA_BOOST
  (`radio_pa_pin: BOOST`, the default); the W / CW versions on PA0
  (`radio_pa_pin: RFO`, at most 13 dBm).
* Another ESP32 board? Set `board` and the `radio_*_pin` substitutions in
  your device YAML; each radio file lists its pin names at the top.

### Parts

| Part | Notes |
|---|---|
| Seeed Studio XIAO ESP32-S3 | Comes with a small WiFi antenna for its u.FL socket; use it |
| One 433 MHz radio module | See [Choosing a radio](#choosing-a-radio) |
| 433 MHz antenna | SMA or u.FL to suit the module. A coiled whip is noticeably better than a short stub |
| 10 µF capacitor (marked 106) | Across the radio's 3.3 V and GND, right at the module. A 100 nF one beside it is a bonus |
| Jumper wires | Keep them short; solid-core wire survives handling better than thin stranded |
| USB-C 5 V power supply | Any phone charger |

### Steps

1. Wire the two boards as above. Short wires (under 10 cm) keep the SPI bus reliable.
2. Solder the 10 µF capacitor across the radio's 3.3 V and GND pins, right at the module.
3. Fit the 433 MHz antenna before powering up (transmitting without an antenna can damage the radio), and plug the WiFi antenna into the XIAO.
4. Flash the firmware and add the integration (next section). A new board's first flash is over USB.
5. Press **Radio self-test** (transmitter's device page, Diagnostic) with the ESPHome log open: it checks the radio answers and is set up.
6. If the collar misses some commands, sweep **RF frequency trim** (Configuration) while sending beeps, and keep the middle of the range where every beep lands. Radio crystals are often 10–30 kHz off.

## Install

### 1. Firmware (ESPHome)

1. In the ESPHome Device Builder, create a device named `jugbow-transmitter`
   for a Seeed XIAO ESP32-S3, then replace its YAML with
   [`esphome/jugbow-transmitter.yaml`](esphome/jugbow-transmitter.yaml).
2. **Pick your radio** on the marked line in its `packages:` block:
   `radio-cc1101`, `radio-sx127x`, `radio-sx126x` or `radio-sx1231`.
   That file pulls the firmware from this repository (the shared
   `esphome/jugbow/core.yaml` plus your radio's package), so a fix here
   reaches your board the next time you install. Set `ref:` to a release tag
   to stay on one version.
3. Make sure your ESPHome `secrets.yaml` has `wifi_ssid`, `wifi_password`,
   `encryption_key` (a 32-byte base64 API key), `ota_password` and
   `ap_password`.
4. Install it (the first time over USB), and add the device to Home
   Assistant (ESPHome integration).
5. The protocol is described at the top of `esphome/jugbow/core.yaml`;
   wiring is [above](#hardware).

### 2. Integration + card (HACS)

1. **Settings → Marketplace** (HACS on older Home Assistant) → ⋮ →
   **Custom repositories** → add this repository's URL, type **Integration**.
2. Install **Jugbow Dog Collar Remote**, then restart Home Assistant.
3. **Settings → Devices & services → Add integration → Jugbow Dog Collar Remote**, and
   pick the transmitter.
4. Add collars: on the integration page select **Auto-add from remote** and
   press a button on the collar's remote, or use **Add collar** to type the
   remote ID and channel.

### 3. The card

Add a card to a dashboard:

```yaml
type: custom:jugbow-remote-card
# optional
title: Trainer remote
collar: Rex          # collar shown first (the card remembers your last pick)
```

The card finds every collar by itself. It shows a collar dropdown (name, with
remote ID and channel underneath), a dial per command (beep 1–8, vibrate
1–16, shock 1–that collar's limit), press-and-hold buttons and STOP.

## Entities per collar

Each collar is a device with:

| Entity | What it does |
|---|---|
| `number.<collar>_beep_level` / `_vibrate_level` / `_shock_level` | The dials (remembered across restarts; shock tops out at the collar's limit) |
| `button.<collar>_beep` / `_vibrate` / `_shock` | Send once at the dial's level |
| `button.<collar>_stop` | Interrupt the collar (sends Beep 1) |
| `sensor.<collar>_last_command` | Last command sent; its attributes feed the card |

The limits themselves are not entities on purpose — change them under the
collar on the integration page (**⋮ → Reconfigure**), so nothing on a
dashboard can raise them.

## Services

| Service | Fields | |
|---|---|---|
| `jugbow.press` | `collar` (device), `mode` (beep/vibrate/shock), `level` (optional), `hold` | Send now; with `hold: true` keep repeating until `jugbow.release` |
| `jugbow.release` | `collar` | Stop repeating |
| `jugbow.stop` | `collar` | Interrupt the collar |

An event `jugbow_sent` is fired for every command sent.

## Tests

```bash
pip install pytest-homeassistant-custom-component
pytest                                   # integration: flows, limits, discovery
python3 esphome/test/extract_and_test.py # firmware protocol code vs 104 captured packets
python3 esphome/test/make_builds.py      # then: esphome compile esphome/test/build-<radio>.yaml
```

## Safety

This controls a device worn by an animal. Shock is **off** for every new
collar until you turn it on for that collar, and every collar has its own
maximum shock level and hold time. Test with the collar off the dog.
