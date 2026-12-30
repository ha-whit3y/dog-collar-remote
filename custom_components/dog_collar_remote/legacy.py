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
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_CHANNEL,
    CONF_ESPHOME_ENTRY,
    CONF_KEY,
    CONF_MODEL,
    CONF_NODE,
    CONF_REMOTE,
    CONF_REMOTE_ID,
    SUBENTRY_COLLAR,
    SUBENTRY_REMOTE,
    SUBENTRY_TRANSMITTER,
)
from .models import DT612

LEGACY_DOMAIN = "jugbow"


@callback
def legacy_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """The old integration's entries (not "ignored" discoveries)."""
    return hass.config_entries.async_entries(LEGACY_DOMAIN, include_ignore=False)


@callback
def legacy_subentries(hass: HomeAssistant) -> list[dict[str, Any]]:
    """The old setup as sub-entries for the new entry."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()      # two old entries may overlap

    # Remote ID -> key of its virtual transmitter. The old integration only
    # knew the DT-612.
    keys: dict[str, str] = {}

    def remote_key(remote_id: str) -> str:
        if remote_id not in keys:
            keys[remote_id] = secrets.token_hex(8)
            add(
                SUBENTRY_REMOTE,
                DT612.name if len(keys) == 1 else f"{DT612.name} ({remote_id})",
                f"{DT612.key}_{remote_id}",
                {CONF_KEY: keys[remote_id], CONF_MODEL: DT612.key, CONF_REMOTE_ID: remote_id},
            )
        return keys[remote_id]

    def add(kind: str, title: str, unique_id: str | None, data: dict[str, Any]) -> None:
        if (kind, unique_id) in seen:
            return
        seen.add((kind, unique_id))
        out.append({"subentry_type": kind, "title": title, "unique_id": unique_id, "data": data})

    for entry in legacy_entries(hass):
        # 2.0-2.2: the entry itself was the transmitter.
        if CONF_NODE in entry.data:
            es_id = entry.data.get(CONF_ESPHOME_ENTRY)
            add(SUBENTRY_TRANSMITTER, entry.title, es_id,
                {CONF_ESPHOME_ENTRY: es_id, CONF_NODE: entry.data[CONF_NODE]})
        # 2.3: transmitters are sub-entries. Collars always were.
        for sub in entry.subentries.values():
            data = dict(sub.data)
            if sub.subentry_type == SUBENTRY_TRANSMITTER:
                add(SUBENTRY_TRANSMITTER, sub.title, sub.unique_id, data)
            elif sub.subentry_type == SUBENTRY_COLLAR:
                key = remote_key(str(data.pop(CONF_REMOTE_ID)).upper())
                add(SUBENTRY_COLLAR, sub.title, f"{key}_{data[CONF_CHANNEL]}", {CONF_REMOTE: key, **data})
    return out


async def async_remove_legacy(hass: HomeAssistant) -> None:
    """Remove the old entries (their devices and entities go with them)."""
    for entry in hass.config_entries.async_entries(LEGACY_DOMAIN):
        await hass.config_entries.async_remove(entry.entry_id)
