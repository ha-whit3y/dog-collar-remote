"""Jugbow Dog Collar Remote — control Jugbow DT-612 training collars from Home Assistant.

How the pieces fit (since 2.3):

    Config entry = "Jugbow Dog Collar Remote". There is one; it holds:
    Transmitter  = a sub-entry: one ESPHome device running the jugbow firmware
                   (ESP32 + CC1101 or SX127x; firmware 3.0+ reports which).
                   Add as many as you like ("Add transmitter").
    Collar       = a sub-entry: a name, the remote ID and channel the collar
                   obeys, and its own safety limits.
                   ANY transmitter can send to ANY collar.
    Hub          = hub.py; the one place that enforces the limits, picks the
                   transmitter and calls the firmware.
    Card         = frontend/jugbow-remote-card.js, served by this integration
                   and added to the dashboard as  type: custom:jugbow-remote-card
                   (a transmitter dropdown appears when there are two or more).

Before 2.3 each transmitter was its own config entry with its collars under
it. async_migrate_entry turns such an entry into the new layout in place:
the transmitter becomes a transmitter sub-entry, the collars stay as they
are (same entities, same entity IDs, same dashboard).

This file sets the entry up, migrates old entries, registers the
jugbow.press / release / stop services, and serves the card's JavaScript.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import MappingProxyType

import voluptuous as vol
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_COLLAR,
    ATTR_HOLD,
    ATTR_LEVEL,
    ATTR_MODE,
    ATTR_TRANSMITTER,
    CONF_ESPHOME_ENTRY,
    CONF_NODE,
    DOMAIN,
    ENTRY_TITLE,
    MODES,
    SERVICE_PRESS,
    SERVICE_RELEASE,
    SERVICE_STOP,
    SUBENTRY_TRANSMITTER,
    VERSION,
)
from .hub import Hub

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.NUMBER, Platform.SENSOR]

# This integration is set up only from the UI (config entries).
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type JugbowConfigEntry = ConfigEntry[Hub]

# Where the card's JavaScript is served from. The ?v= suffix changes with each
# release so browsers fetch the new card instead of a cached old one.
CARD_URL_BASE = f"/{DOMAIN}_static"
CARD_FILE = "jugbow-remote-card.js"
CARD_URL = f"{CARD_URL_BASE}/{CARD_FILE}?v={VERSION}"

# ---- Service schemas ---------------------------------------------------------
# `collar` is the collar's DEVICE ID (each collar shows up as its own device).
# `transmitter` (optional) is a transmitter's DEVICE ID; left out, the hub
# picks one (see hub.py, "Which transmitter sends").
_COLLAR_ONLY = vol.Schema(
    {
        vol.Required(ATTR_COLLAR): cv.string,
        vol.Optional(ATTR_TRANSMITTER): cv.string,
    }
)
_PRESS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_COLLAR): cv.string,
        vol.Required(ATTR_MODE): vol.In(MODES),
        vol.Optional(ATTR_LEVEL): vol.All(vol.Coerce(int), vol.Range(min=1, max=99)),
        vol.Optional(ATTR_HOLD, default=False): cv.boolean,
        vol.Optional(ATTR_TRANSMITTER): cv.string,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """One-time setup: serve the card and register the services."""
    # ---- The card ---------------------------------------------------------
    # Served from this integration's frontend/ folder and loaded on every
    # dashboard, so "type: custom:jugbow-remote-card" just works — no manual
    # Resources entry. (Skipped only where HA runs without its web UI, e.g.
    # in the unit tests.)
    if getattr(hass, "http", None) is not None:
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    CARD_URL_BASE,
                    str(Path(__file__).parent / "frontend"),
                    cache_headers=False,
                )
            ]
        )
    if "frontend" in hass.config.components:
        add_extra_js_url(hass, CARD_URL)

    # ---- Services ---------------------------------------------------------
    async def _press(call: ServiceCall) -> None:
        hub, subentry_id = _resolve_collar(hass, call.data[ATTR_COLLAR])
        await hub.async_press(
            subentry_id,
            call.data[ATTR_MODE],
            call.data.get(ATTR_LEVEL),
            call.data[ATTR_HOLD],
            transmitter_id=_resolve_transmitter(hub, call.data.get(ATTR_TRANSMITTER)),
        )

    async def _release(call: ServiceCall) -> None:
        hub, subentry_id = _resolve_collar(hass, call.data[ATTR_COLLAR])
        await hub.async_release(
            subentry_id, _resolve_transmitter(hub, call.data.get(ATTR_TRANSMITTER))
        )

    async def _stop(call: ServiceCall) -> None:
        hub, subentry_id = _resolve_collar(hass, call.data[ATTR_COLLAR])
        await hub.async_stop(
            subentry_id, _resolve_transmitter(hub, call.data.get(ATTR_TRANSMITTER))
        )

    hass.services.async_register(DOMAIN, SERVICE_PRESS, _press, schema=_PRESS_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_RELEASE, _release, schema=_COLLAR_ONLY)
    hass.services.async_register(DOMAIN, SERVICE_STOP, _stop, schema=_COLLAR_ONLY)
    return True


@callback
def _jugbow_identifier(hass: HomeAssistant, device_id: str) -> tuple[dr.DeviceEntry, str | None]:
    """A device and its jugbow identifier (= the sub-entry ID it stands for)."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"No device with ID {device_id}.")
    ident = next((i[1] for i in device.identifiers if i[0] == DOMAIN), None)
    return device, ident


@callback
def _resolve_collar(hass: HomeAssistant, device_id: str) -> tuple[Hub, str]:
    """Turn a collar's device ID into (the Hub, the collar's sub-entry ID)."""
    device, subentry_id = _jugbow_identifier(hass, device_id)
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if (
            entry is not None
            and entry.domain == DOMAIN
            and entry.state is ConfigEntryState.LOADED
            and subentry_id in entry.runtime_data.collars
        ):
            return entry.runtime_data, subentry_id
    raise ServiceValidationError("That device is not a Jugbow collar (or it isn't loaded).")


@callback
def _resolve_transmitter(hub: Hub, device_id: str | None) -> str | None:
    """Turn a transmitter's device ID into its sub-entry ID (None = let the hub pick)."""
    if not device_id:
        return None
    _device, subentry_id = _jugbow_identifier(hub.hass, device_id)
    if subentry_id not in hub.transmitters:
        raise ServiceValidationError("That device is not a Jugbow transmitter.")
    return subentry_id


# =============================================================================
#  Migration: 2.0-2.2 (entry = transmitter) -> 2.3 (entry holds transmitters)
# =============================================================================
async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Turn an old transmitter entry into the new one-entry layout, in place.

    Version 1 entry:  data = {esphome_entry_id, esphome_node}, title = the
                      transmitter's name, sub-entries = collars.
    Version 2 entry:  data = {}, title = "Jugbow Dog Collar Remote",
                      sub-entries = that transmitter + the same collars.

    The collars are untouched, so their devices, entities and entity IDs (and
    the dashboard) stay exactly as they were. The transmitter's device is
    moved onto its new sub-entry, so it keeps its device ID too.
    """
    if entry.version > 2:
        return False                       # from a newer release: don't touch
    if entry.version == 2:
        return True

    old = dict(entry.data)
    _LOGGER.info("Migrating jugbow entry '%s' to the multi-transmitter layout", entry.title)
    tx_sub = ConfigSubentry(
        data=MappingProxyType(
            {CONF_ESPHOME_ENTRY: old.get(CONF_ESPHOME_ENTRY), CONF_NODE: old[CONF_NODE]}
        ),
        subentry_type=SUBENTRY_TRANSMITTER,
        title=entry.title,
        unique_id=old.get(CONF_ESPHOME_ENTRY),
    )
    hass.config_entries.async_add_subentry(entry, tx_sub)

    # The transmitter device was identified by the ENTRY ID; it now belongs
    # to (and is identified by) its sub-entry.
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    if device is not None:
        dev_reg.async_update_device(
            device.id,
            new_identifiers={(DOMAIN, tx_sub.subentry_id)},
            add_config_entry_id=entry.entry_id,
            add_config_subentry_id=tx_sub.subentry_id,
        )
        # ...and drop its old link to the entry itself (sub-entry None).
        dev_reg.async_update_device(
            device.id, remove_config_entry_id=entry.entry_id, remove_config_subentry_id=None
        )
        # Collars used to show "Connected via <transmitter>". Any transmitter
        # can reach any collar now, so that link no longer means anything.
        for other in list(dev_reg.devices.values()):
            if other.via_device_id == device.id:
                dev_reg.async_update_device(other.id, via_device_id=None)

    # Only one "Jugbow Dog Collar Remote" entry is normal. If there were two
    # old transmitter entries, the second keeps its own title so they can be
    # told apart; its transmitter and collars still work together.
    others = [
        e for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id and e.version >= 2
    ]
    hass.config_entries.async_update_entry(
        entry,
        data={},
        title=entry.title if others else ENTRY_TITLE,
        unique_id=DOMAIN if not others else entry.unique_id,
        version=2,
    )
    return True


# =============================================================================
#  Set-up / unload
# =============================================================================
async def async_setup_entry(hass: HomeAssistant, entry: JugbowConfigEntry) -> bool:
    """Set up every transmitter and every collar."""
    hub = Hub(hass, entry)
    entry.runtime_data = hub

    # Each transmitter as a device (on the integration page, under its
    # sub-entry). hub.async_start() adds the radio chip to the model.
    dev_reg = dr.async_get(hass)
    for tx in hub.transmitters.values():
        dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=tx.subentry_id,
            identifiers={(DOMAIN, tx.subentry_id)},
            name=tx.name,
            manufacturer="Jugbow HA",
            model="ESP32 transmitter",
            sw_version=VERSION,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.async_start()

    # Adding, editing or removing a transmitter or collar changes the entry's
    # sub-entries; reloading rebuilds everything from scratch.
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_change))
    return True


async def _async_reload_on_change(hass: HomeAssistant, entry: JugbowConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: JugbowConfigEntry) -> bool:
    """Tear everything down."""
    entry.runtime_data.async_stop_listening()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: JugbowConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a stale device (not a current collar or transmitter)."""
    hub = entry.runtime_data
    return not any(
        ident[0] == DOMAIN and (ident[1] in hub.collars or ident[1] in hub.transmitters)
        for ident in device.identifiers
    )
