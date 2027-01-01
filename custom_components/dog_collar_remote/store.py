"""Where the setup is kept: reading and changing the two config entries' data.

    physical group   data = {"group": "physical", "transmitters": {id: {...}}}
    virtual group    data = {"group": "virtual",  "remotes": {id: {...}},
                                                   "collars": {id: {...}}}

Plain data instead of sub-entries, because Home Assistant draws every sub-entry
as a row of its own around its device, so each thing would be listed twice.

Nothing here talks to a radio. hub.py keeps the live objects.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_CHANNEL,
    CONF_GROUP,
    CONF_MODEL,
    CONF_REMOTE,
    CONF_REMOTE_ID,
    DOMAIN,
    GROUP_PHYSICAL,
    GROUP_VIRTUAL,
    KIND_COLLARS,
    KIND_REMOTES,
    KIND_TRANSMITTERS,
)

# Which group each kind of item lives in.
GROUP_OF = {
    KIND_TRANSMITTERS: GROUP_PHYSICAL,
    KIND_REMOTES: GROUP_VIRTUAL,
    KIND_COLLARS: GROUP_VIRTUAL,
}


@callback
def group_entry(hass: HomeAssistant, group: str) -> ConfigEntry | None:
    """The config entry of a group, if it has been made."""
    return next(
        (
            e
            for e in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
            if e.data.get(CONF_GROUP) == group
        ),
        None,
    )


@callback
def items(hass: HomeAssistant, kind: str) -> dict[str, dict[str, Any]]:
    """Everything of one kind: item ID -> data."""
    entry = group_entry(hass, GROUP_OF[kind])
    return dict(entry.data.get(kind, {})) if entry else {}


@callback
def add_items(hass: HomeAssistant, entry: ConfigEntry, new: dict[str, dict[str, Any]]) -> None:
    """Add items ({kind: {id: data}}) to a group, and reload it so they appear."""
    data = deepcopy(dict(entry.data))
    for kind, more in new.items():
        data.setdefault(kind, {}).update(more)
    hass.config_entries.async_update_entry(entry, data=data)
    hass.config_entries.async_schedule_reload(entry.entry_id)


@callback
def update_item(hass: HomeAssistant, kind: str, item_id: str, **changes: Any) -> None:
    """Change some of an item's data. No reload: the caller updates the live object."""
    entry = group_entry(hass, GROUP_OF[kind])
    if entry is None or item_id not in entry.data.get(kind, {}):
        return
    data = deepcopy(dict(entry.data))
    data[kind][item_id].update(changes)
    hass.config_entries.async_update_entry(entry, data=data)


@callback
def remove_item(hass: HomeAssistant, kind: str, item_id: str) -> None:
    """Forget an item (its device was deleted)."""
    entry = group_entry(hass, GROUP_OF[kind])
    if entry is None or item_id not in entry.data.get(kind, {}):
        return
    data = deepcopy(dict(entry.data))
    del data[kind][item_id]
    hass.config_entries.async_update_entry(entry, data=data)


@callback
def async_remove_item_device(hass: HomeAssistant, item_id: str) -> None:
    """Remove the device that stands for a transmitter or remote."""
    dev_reg = dr.async_get(hass)
    for entry in hass.config_entries.async_entries(DOMAIN):
        for device in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
            if (DOMAIN, item_id) in device.identifiers:
                dev_reg.async_remove_device(device.id)


# ---- Look-ups ------------------------------------------------------------------
@callback
def find_remote(hass: HomeAssistant, model: str, remote_id: str) -> str | None:
    """Item ID of the virtual transmitter with this model and remote ID."""
    for item_id, data in items(hass, KIND_REMOTES).items():
        if data[CONF_MODEL] == model and data[CONF_REMOTE_ID] == remote_id:
            return item_id
    return None


@callback
def collar_on(
    hass: HomeAssistant, remote: str, channel: int, ignore: str | None = None
) -> str | None:
    """Item ID of the collar on this channel of this virtual transmitter, if any."""
    for item_id, data in items(hass, KIND_COLLARS).items():
        if item_id != ignore and data[CONF_REMOTE] == remote and data[CONF_CHANNEL] == channel:
            return item_id
    return None


@callback
def heard_collar(hass: HomeAssistant, model: str, remote_id: str, channel: int) -> str | None:
    """Item ID of the collar that a heard remote ID + channel belongs to, if any."""
    remote = find_remote(hass, model, remote_id)
    return collar_on(hass, remote, channel) if remote else None
