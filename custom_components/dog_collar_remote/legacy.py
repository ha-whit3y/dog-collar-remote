"""Bring a setup over from the old "jugbow" integration.

Until 2.3.1 this project was called "Jugbow Dog Collar Remote" and its
integration's internal name (domain) was `jugbow`. Home Assistant can't rename
a domain, so 3.0 installs as a new integration. When it is added and an old
entry exists, the config flow offers to move everything over:

    transmitters   which ESPHome devices they are
    collars        name, remote ID, channel and every safety limit

The old entry is then removed, which frees its entity IDs, so the new
entities get the same ones (unless you had renamed them by hand).
Works whether or not the old integration's files are still installed.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import CONF_ESPHOME_ENTRY, CONF_NODE, SUBENTRY_COLLAR, SUBENTRY_TRANSMITTER

LEGACY_DOMAIN = "jugbow"


@callback
def legacy_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """The old integration's entries (not "ignored" discoveries)."""
    return hass.config_entries.async_entries(LEGACY_DOMAIN, include_ignore=False)


@callback
def legacy_subentries(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Every old transmitter and collar, as sub-entries for the new entry."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()      # two old entries may overlap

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
            if sub.subentry_type in (SUBENTRY_TRANSMITTER, SUBENTRY_COLLAR):
                add(sub.subentry_type, sub.title, sub.unique_id, dict(sub.data))
    return out


async def async_remove_legacy(hass: HomeAssistant) -> None:
    """Remove the old entries (their devices and entities go with them)."""
    for entry in hass.config_entries.async_entries(LEGACY_DOMAIN):
        await hass.config_entries.async_remove(entry.entry_id)
