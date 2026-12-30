"""Dog Collar Remote — control dog training collars from Home Assistant.

How the pieces fit:

    Config entry = "Dog Collar Remote". There is one; it holds:
    Transmitter  = the PHYSICAL transmitter: one ESPHome device running this
                   project's firmware (ESP32 + CC1101 or SX127x).
    Remote       = the VIRTUAL transmitter: the handheld remote being
                   reproduced. Its model (models.py) and its remote ID.
    Collar       = belongs to one virtual transmitter: a name, a channel and
                   its own safety limits.
                   All three are sub-entries and devices; add as many as you
                   like. ANY physical transmitter can send for ANY virtual one.
    Models       = models.py: what each kind of remote is called and can do.
    Hub          = hub.py; the one place that enforces the limits, picks the
                   transmitter and calls the firmware.
    Card         = frontend/dog-collar-remote-card.js, served by this integration
                   and added to the dashboard as  type: custom:dog-collar-remote-card

Coming from the old "jugbow" integration (2.3.1 and older)? legacy.py moves
its transmitters and collars over when this one is added.

This file sets the entry up, registers the
dog_collar_remote.press / release / stop services, and serves the card's JavaScript.
"""

from __future__ import annotations

import logging
from pathlib import Path

import voluptuous as vol
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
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
    DOMAIN,
    MODES,
    SERVICE_PRESS,
    SERVICE_RELEASE,
    SERVICE_STOP,
    VERSION,
)
from .hub import Hub

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.NUMBER, Platform.SENSOR]

# This integration is set up only from the UI (config entries).
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type DogCollarRemoteConfigEntry = ConfigEntry[Hub]

# Where the card's JavaScript is served from. The ?v= suffix changes with each
# release so browsers fetch the new card instead of a cached old one.
CARD_URL_BASE = f"/{DOMAIN}_static"
CARD_FILE = "dog-collar-remote-card.js"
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
    # dashboard, so "type: custom:dog-collar-remote-card" just works — no manual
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
def _own_identifier(hass: HomeAssistant, device_id: str) -> tuple[dr.DeviceEntry, str | None]:
    """A device and its identifier in this integration (= the sub-entry ID it stands for)."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"No device with ID {device_id}.")
    ident = next((i[1] for i in device.identifiers if i[0] == DOMAIN), None)
    return device, ident


@callback
def _resolve_collar(hass: HomeAssistant, device_id: str) -> tuple[Hub, str]:
    """Turn a collar's device ID into (the Hub, the collar's sub-entry ID)."""
    _device, subentry_id = _own_identifier(hass, device_id)
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED and subentry_id in entry.runtime_data.collars:
            return entry.runtime_data, subentry_id
    raise ServiceValidationError("That device is not one of your collars (or it isn't loaded).")


@callback
def _resolve_transmitter(hub: Hub, device_id: str | None) -> str | None:
    """Turn a transmitter's device ID into its sub-entry ID (None = let the hub pick)."""
    if not device_id:
        return None
    _device, subentry_id = _own_identifier(hub.hass, device_id)
    if subentry_id not in hub.transmitters:
        raise ServiceValidationError("That device is not one of your physical transmitters.")
    return subentry_id


# =============================================================================
#  Set-up / unload
# =============================================================================
async def async_setup_entry(hass: HomeAssistant, entry: DogCollarRemoteConfigEntry) -> bool:
    """Set up every physical transmitter, virtual transmitter and collar."""
    hub = Hub(hass, entry)
    entry.runtime_data = hub

    # Each physical transmitter as a device (on the integration page, under its
    # sub-entry). hub.async_start() adds the radio chip to the model.
    dev_reg = dr.async_get(hass)
    for tx in hub.transmitters.values():
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=tx.subentry_id,
            identifiers={(DOMAIN, tx.subentry_id)},
            name=tx.name,
            manufacturer="Dog Collar Remote",
            model="ESP32 transmitter",
            sw_version=VERSION,
        )
        tx.device_id = device.id

    # Each virtual transmitter as a device...
    for remote in hub.remotes.values():
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=remote.subentry_id,
            identifiers={(DOMAIN, remote.subentry_id)},
            name=remote.name,
            manufacturer=remote.model.brands,
            model=remote.model.number,
            serial_number=remote.remote_id,
            sw_version=VERSION,
        )
        remote.device_id = device.id

    # ...and each collar, as a child ("connected via") of its virtual
    # transmitter. The link is set with a separate update because that works
    # the same on every supported Home Assistant version.
    for collar in hub.collars.values():
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            config_subentry_id=collar.subentry_id,
            identifiers={(DOMAIN, collar.subentry_id)},
            name=collar.name,
            manufacturer=collar.remote.model.brands,
            # Second line on the device page: the model and channel.
            model=f"{collar.remote.model.number} · channel {collar.channel}",
            sw_version=VERSION,
        )
        dev_reg.async_update_device(device.id, via_device_id=collar.remote.device_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.async_start()

    # Adding, editing or removing a transmitter or collar changes the entry's
    # sub-entries; reloading rebuilds everything from scratch.
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_change))
    return True


async def _async_reload_on_change(hass: HomeAssistant, entry: DogCollarRemoteConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DogCollarRemoteConfigEntry) -> bool:
    """Tear everything down."""
    entry.runtime_data.async_stop_listening()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: DogCollarRemoteConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a stale device (not one that is still set up)."""
    return not any(
        ident[0] == DOMAIN and ident[1] in entry.subentries for ident in device.identifiers
    )
