"""Base classes of the entities: one for a collar's, one for a virtual transmitter's.

A virtual transmitter (the handheld remote being reproduced) is a device; its
collars are CHILD devices of it, so Home Assistant lists them underneath. A
collar never belongs to a physical transmitter: any of those can send to it.

Everything about a collar is on its own page: controls, and its settings
(channel and safety limits) under "Configuration".
"""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

from .const import DOMAIN, SIGNAL_COLLAR_UPDATED, SIGNAL_REMOTE_UPDATED
from .hub import Collar, Hub, Remote


class CollarEntity(Entity):
    """Something that belongs to one collar."""

    _attr_has_entity_name = True
    _attr_should_poll = False        # we push updates; nothing to poll

    # A short role name ("beep_level", "beep", "stop", "info", ...). Used for
    # the unique ID and so the card can find this entity (see Collar.entity_ids).
    role: str = ""
    # The platform ("switch", "number", ...) and name part of a new entity's ID.
    id_platform: str = ""
    id_suffix: str = ""

    def __init__(self, hub: Hub, collar: Collar) -> None:
        self.hub = hub
        self.collar = collar
        # Unique per collar + role; survives renames and restarts.
        self._attr_unique_id = f"{collar.item_id}_{self.role}"
        # The device itself is made in __init__.py; this joins it.
        self._attr_device_info = ChildDeviceInfo(
            identifiers={(DOMAIN, collar.item_id)},
            name=collar.name,
            parent_device_id=collar.remote.device_id,
        )
        # Suggested entity ID for a NEW entity, e.g. "number.rex_beep_level".
        # Left to HA, a child device's would start with its remote's name too.
        self.entity_id = f"{self.id_platform}.{slugify(f'{collar.name} {self.id_suffix or self.role}')}"

    async def async_added_to_hass(self) -> None:
        """Register with the collar and follow its updates."""
        await super().async_added_to_hass()
        # Let the collar (and through it, the card) know our entity ID.
        self.collar.entity_ids[self.role] = self.entity_id
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_COLLAR_UPDATED.format(self.collar.item_id),
                self._handle_collar_update,
            )
        )
        # Tell the collar's sensor, which publishes entity IDs to the card.
        async_dispatcher_send(self.hass, SIGNAL_COLLAR_UPDATED.format(self.collar.item_id))

    @callback
    def _handle_collar_update(self) -> None:
        """Something about this collar changed; redraw. Subclasses may extend."""
        self.async_write_ha_state()


class RemoteEntity(Entity):
    """Something that belongs to a virtual transmitter itself."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: Hub, remote: Remote, role: str) -> None:
        self.hub = hub
        self.remote = remote
        self._attr_unique_id = f"{remote.item_id}_{role}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, remote.item_id)})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_REMOTE_UPDATED.format(self.remote.item_id),
                self.async_write_ha_state,
            )
        )
