"""Bring an existing setup over to the current layout.

1. From 3.0 (config entry version 1): one entry, with a sub-entry for every
   transmitter, remote and collar. Now there are two entries (groups) that keep
   them as plain data (store.py). Devices and entities are MOVED, not made
   again, so their IDs, names, areas and history stay, and dashboards and
   automations keep working.

   The existing entry becomes the virtual group. Its physical transmitters are
   set aside in its data (CONF_PENDING); an import flow then makes the physical
   group from them, and that group takes over their devices.

2. From the "jugbow" integration (2.3.1 and older): see legacy.py, which ends
   the same way, with pending transmitters.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_GROUP,
    CONF_PENDING,
    CONF_REMOTE,
    DOMAIN,
    GROUP_TITLES,
    GROUP_VIRTUAL,
    KIND_COLLARS,
    KIND_REMOTES,
    KIND_TRANSMITTERS,
)
from .store import group_entry

_LOGGER = logging.getLogger(__name__)

# In version 1, collars pointed at a random key that was stored on the remote.
_OLD_KEY = "key"


async def async_migrate(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Version 1 (sub-entries) -> version 2 (two groups)."""
    if entry.version > 2:
        return False                                  # made by a newer version
    if entry.version == 2:
        return True

    subs = dict(entry.subentries)
    transmitters: dict[str, Any] = {}
    remotes: dict[str, Any] = {}
    collars: dict[str, Any] = {}
    by_key: dict[str, str] = {}
    for sid, sub in subs.items():
        data = {CONF_NAME: sub.title, **sub.data}
        if sub.subentry_type == "transmitter":
            transmitters[sid] = data
        elif sub.subentry_type == "remote":
            by_key[data.pop(_OLD_KEY)] = sid
            remotes[sid] = data
    for sid, sub in subs.items():
        if sub.subentry_type != "collar":
            continue
        remote = by_key.get(sub.data.get(CONF_REMOTE))
        if remote is None:
            # Its virtual transmitter was deleted earlier; it was out of use.
            _LOGGER.warning("Collar %s has no virtual transmitter; not taken over", sub.title)
            continue
        collars[sid] = {CONF_NAME: sub.title, **sub.data, CONF_REMOTE: remote}

    # Take entities and devices out of their sub-entry, or they would be deleted
    # with it. Entities first: one left behind in its device's old sub-entry
    # would be removed when the device moves.
    keep = {*transmitters, *remotes, *collars}
    ent_reg = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if ent.config_subentry_id in keep:
            ent_reg.async_update_entity(ent.entity_id, config_subentry_id=None)
    dev_reg = dr.async_get(hass)
    for device in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
        if device.config_subentry_id in keep:
            dev_reg.async_update_device(device.id, new_config_subentry_id=None)

    hass.config_entries.async_update_entry(
        entry,
        title=GROUP_TITLES[GROUP_VIRTUAL],
        unique_id=GROUP_VIRTUAL,
        data={
            CONF_GROUP: GROUP_VIRTUAL,
            KIND_REMOTES: remotes,
            KIND_COLLARS: collars,
            CONF_PENDING: transmitters,
        },
        version=2,
    )
    for sid in subs:
        hass.config_entries.async_remove_subentry(entry, sid)

    # Notices of the old layout.
    for domain, issue in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue.startswith("orphan_collar_"):
            ir.async_delete_issue(hass, DOMAIN, issue)
    _LOGGER.info(
        "Setup moved to the new layout: %d physical and %d virtual transmitters, %d collars",
        len(transmitters), len(remotes), len(collars),
    )
    return True


@callback
def async_clear_subentries(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Take every entity and device that is left in a sub-entry out of it.

    Normally async_migrate has done that. But HA saves the entries sooner than
    the registries, so after a power cut in between, the entry is in the new
    layout while its devices are still in the old one.
    """
    ent_reg, dev_reg = er.async_get(hass), dr.async_get(hass)
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if ent.config_subentry_id:
            ent_reg.async_update_entity(ent.entity_id, config_subentry_id=None)
    for device in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
        if device.config_subentry_id:
            dev_reg.async_update_device(device.id, new_config_subentry_id=None)


@callback
def async_start_pending(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Make the physical group from transmitters that were set aside, if any."""
    if pending := entry.data.get(CONF_PENDING):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data={KIND_TRANSMITTERS: dict(pending)}
            )
        )


@callback
def async_take_over(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The physical group is being set up: move its devices here from the virtual one."""
    virtual = group_entry(hass, GROUP_VIRTUAL)
    if virtual is None:
        return
    async_clear_subentries(hass, virtual)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    ours = {(DOMAIN, item_id) for item_id in entry.data.get(KIND_TRANSMITTERS, {})}
    for device in list(dr.async_entries_for_config_entry(dev_reg, virtual.entry_id)):
        if not ours & device.identifiers:
            continue
        for ent in er.async_entries_for_device(ent_reg, device.id, include_disabled_entities=True):
            if ent.config_entry_id == virtual.entry_id:
                ent_reg.async_update_entity(ent.entity_id, config_entry_id=entry.entry_id)
        dev_reg.async_update_device(device.id, new_config_entry_id=entry.entry_id)
    if CONF_PENDING not in virtual.data:
        return
    # Those that aren't in this group yet stay pending (the import is still to come).
    left = {
        i: d
        for i, d in virtual.data[CONF_PENDING].items()
        if i not in entry.data.get(KIND_TRANSMITTERS, {})
    }
    data = {k: v for k, v in virtual.data.items() if k != CONF_PENDING}
    if left:
        data[CONF_PENDING] = left
    hass.config_entries.async_update_entry(virtual, data=data)
