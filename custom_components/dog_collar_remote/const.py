"""Constants for the Dog Collar Remote integration.

Everything that more than one file needs lives here, so a value (a command
byte, a limit, a config key) is only ever written down once.
"""

from __future__ import annotations

from typing import Final

# -----------------------------------------------------------------------------
#  Identity
# -----------------------------------------------------------------------------
DOMAIN: Final = "dog_collar_remote" # folder name, service prefix, entity platform
VERSION: Final = "3.1.0"            # keep in step with manifest.json

# The integration has ONE config entry ("Dog Collar Remote") holding three kinds
# of sub-entry, each shown as a device:
#   transmitter  PHYSICAL transmitter: our ESP32 + radio board
#   remote       VIRTUAL transmitter: the handheld remote being reproduced
#                (its model and its remote ID)
#   collar       a collar, which belongs to one virtual transmitter
# Any physical transmitter can send for any virtual one.
SUBENTRY_TRANSMITTER: Final = "transmitter"
SUBENTRY_REMOTE: Final = "remote"
SUBENTRY_COLLAR: Final = "collar"
# Title of the one config entry.
ENTRY_TITLE: Final = "Dog Collar Remote"
# An extra sub-entry type, only so the integration page gets a
# "Auto-add from remote" button next to "Add collar". Its flow never creates a
# "learn" sub-entry: it adds a normal collar sub-entry and finishes.
SUBENTRY_LEARN: Final = "learn"
# How long "Auto-add from remote" listens for a press before giving up.
LEARN_TIMEOUT: Final = 60

# -----------------------------------------------------------------------------
#  Physical transmitter (sub-entry) data keys
# -----------------------------------------------------------------------------
# The ESPHome node name of the transmitter, with "-" turned into "_", e.g.
# "collar_transmitter". HA registers the firmware's API actions as
# esphome.<node>_<action>, so this is all we need to talk to it.
CONF_NODE: Final = "esphome_node"
# Config entry ID of the transmitter in the ESPHome integration. Used to find
# the firmware's "Heard packet" sensor (learn mode feed) at every start-up, so
# it is picked up even if the firmware is updated after this is set up.
CONF_ESPHOME_ENTRY: Final = "esphome_entry_id"

# Name of the firmware's learn-mode text sensor, as the ESPHome YAML names it.
HEARD_SENSOR_NAME: Final = "Heard packet"
# Firmware 3.0+: diagnostic text sensor naming the radio chip it was built
# for (CC1101 or SX127x). Shown as the transmitter's model.
RADIO_SENSOR_NAME: Final = "Radio"

# -----------------------------------------------------------------------------
#  Virtual transmitter ("remote" sub-entry) data keys
# -----------------------------------------------------------------------------
# A random key made when it is added. Collars point at this key, so the name,
# model and remote ID can all be edited later without touching the collars.
CONF_KEY: Final = "key"
CONF_MODEL: Final = "model"                 # a key of models.MODELS, e.g. "dt612"
CONF_REMOTE_ID: Final = "remote_id"         # hex, upper case; its length depends on the model

# -----------------------------------------------------------------------------
#  Collar (sub-entry) data keys
# -----------------------------------------------------------------------------
CONF_REMOTE: Final = "remote"               # CONF_KEY of its virtual transmitter
CONF_CHANNEL: Final = "channel"             # which of the remote's channels it's on
CONF_SHOCK_ENABLED: Final = "shock_enabled" # per-collar master arm for shock
CONF_MAX_SHOCK: Final = "max_shock"         # highest shock level ever sent
CONF_MAX_HOLD: Final = "max_hold"           # longest a held button may repeat, s

# Defaults a NEW collar starts with. Deliberately cautious: shock off, a low
# cap, and holds limited to 8 s. Each collar's own settings override these.
DEFAULT_SHOCK_ENABLED: Final = False
DEFAULT_MAX_SHOCK: Final = 30
DEFAULT_MAX_HOLD: Final = 8.0

# -----------------------------------------------------------------------------
#  Commands
# -----------------------------------------------------------------------------
# Every command there is, named as the firmware expects it. Which of them a
# collar has, and how far each goes, is up to its model (models.py).
MODE_BEEP: Final = "beep"
MODE_VIBRATE: Final = "vibrate"
MODE_SHOCK: Final = "shock"
MODE_LIGHT: Final = "light"
MODES: Final = (MODE_BEEP, MODE_VIBRATE, MODE_LIGHT, MODE_SHOCK)

# Highest shock level the settings form offers.
SHOCK_CEILING: Final = 99
# Upper bound for the per-collar hold limit the UI offers, seconds.
HOLD_LIMIT_CEILING: Final = 30.0

# -----------------------------------------------------------------------------
#  Services this integration registers (dog_collar_remote.<name>)
# -----------------------------------------------------------------------------
SERVICE_PRESS: Final = "press"      # button down: send now, keep repeating if held
SERVICE_RELEASE: Final = "release"  # button up: stop repeating
SERVICE_STOP: Final = "stop"        # interrupt the collar (sends Beep 1)

ATTR_COLLAR: Final = "collar"       # device ID of a collar (what the card sends)
# Device ID of the PHYSICAL transmitter to send through (optional; the card's
# transmitter dropdown). Left out: the first transmitter, by name.
ATTR_TRANSMITTER: Final = "transmitter"
ATTR_MODE: Final = "mode"
ATTR_LEVEL: Final = "level"
ATTR_HOLD: Final = "hold"

# -----------------------------------------------------------------------------
#  Firmware API action names (esphome.<node>_<name>)
# -----------------------------------------------------------------------------
FW_SEND: Final = "send"
FW_RELEASE: Final = "release"
FW_STOP: Final = "stop"
FW_TRANSMIT: Final = "transmit"     # firmware 3.3+: protocols other than the DT-61's

# "Pair collar" sends beeps for this long (seconds) for the collar to learn from.
PAIR_SECONDS: Final = 4.0

# Event fired on the HA bus each time a collar command goes out, so the card and
# automations can show "last sent".
EVENT_SENT: Final = f"{DOMAIN}_sent"

# Dispatcher signal: "this collar's data changed" (formatted with subentry ID).
SIGNAL_COLLAR_UPDATED: Final = f"{DOMAIN}_collar_updated_{{}}"
# Dispatcher signal: "this transmitter's status changed" (subentry ID).
SIGNAL_TRANSMITTER_UPDATED: Final = f"{DOMAIN}_transmitter_updated_{{}}"
