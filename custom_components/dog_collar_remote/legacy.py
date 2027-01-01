"""Bring a setup over from the old "jugbow" integration.

Until 2.3.1 this project was called "Jugbow Dog Collar Remote" and its
integration's internal name (domain) was `jugbow`. Home Assistant can't rename
a domain, so 3.0 installs as a new integration. When it is added and an old
entry exists, the config flow offers to move everything over:

    transmitters   which ESPHome devices they are (now "physical transmitters")
    collars        name, channel and every safety limit
    remote IDs     each one becomes a virtual transmitter that its collars
                   belong to (the old integration kept the ID on the collar)

The old entry is then removed, which frees its entity IDs, so the new
entities get the same ones (unless you had renamed them by hand).
Works whether or not the old integration's files are still installed.
"""

from __future__ import annotations

import secrets
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_CHANNEL,
    CONF_ESPHOME_ENTRY,
    CONF_MODEL,
    CONF_NODE,
    CONF_REMOTE,
    CONF_REMOTE_ID,
    KIND_COLLARS,
    KIND_REMOTES,
    KIND_TRANSMITTERS,
)
from .models import DT61

LEGACY_DOMAIN = "jugbow"


@callback
def legacy_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """The old integration's entries (not "ignored" discoveries)."""
    return hass.config_entries.async_entries(LEGACY_DOMAIN, include_ignore=False)


@callback
def legacy_items(hass: HomeAssistant) -> dict[str, dict[str, dict[str, Any]]]:
    """The old setup as {kind: {new item ID: data}}; empty if there is none."""
    transmitters: dict[str, dict[str, Any]] = {}
    remotes: dict[str, dict[str, Any]] = {}
    collars: dict[str, dict[str, Any]] = {}
    remote_items: dict[str, str] = {}       # remote ID -> item ID
    seen: set[tuple[Any, ...]] = set()      # two old entries may overlap

    def add_transmitter(name: str, data: dict[str, Any]) -> None:
        es_id = data.get(CONF_ESPHOME_ENTRY)
        if ("transmitter", es_id) not in seen:
            seen.add(("transmitter", es_id))
            transmitters[secrets.token_hex(8)] = {
                CONF_NAME: name, CONF_ESPHOME_ENTRY: es_id, CONF_NODE: data[CONF_NODE]
            }

    def remote_item(remote_id: str) -> str:
        """Its virtual transmitter. (The old integration only knew one model.)"""
        if remote_id not in remote_items:
            remote_items[remote_id] = item_id = secrets.token_hex(8)
            remotes[item_id] = {
                CONF_NAME: DT61.name if len(remote_items) == 1 else f"{DT61.name} ({remote_id})",
                CONF_MODEL: DT61.key,
                CONF_REMOTE_ID: remote_id,
            }
        return remote_items[remote_id]

    for entry in legacy_entries(hass):
        # 2.0-2.2: the entry itself was the transmitter.
        if CONF_NODE in entry.data:
            add_transmitter(entry.title, dict(entry.data))
        # 2.3: transmitters are sub-entries. Collars always were.
        for sub in entry.subentries.values():
            data = dict(sub.data)
            if sub.subentry_type == "transmitter":
                add_transmitter(sub.title, data)
            elif sub.subentry_type == "collar":
                remote = remote_item(str(data.pop(CONF_REMOTE_ID)).upper())
                channel = int(data[CONF_CHANNEL])
                if ("collar", remote, channel) not in seen:
                    seen.add(("collar", remote, channel))
                    collars[secrets.token_hex(8)] = {
                        **data, CONF_NAME: sub.title, CONF_REMOTE: remote, CONF_CHANNEL: channel
                    }
    if not transmitters and not collars:
        return {}
    return {KIND_TRANSMITTERS: transmitters, KIND_REMOTES: remotes, KIND_COLLARS: collars}


async def async_remove_legacy(hass: HomeAssistant) -> None:
    """Remove the old entries (their devices and entities go with them)."""
    for entry in hass.config_entries.async_entries(LEGACY_DOMAIN):
        await hass.config_entries.async_remove(entry.entry_id)
