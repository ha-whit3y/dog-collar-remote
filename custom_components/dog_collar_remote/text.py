"""Per virtual transmitter: the remote ID it sends."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DogCollarRemoteConfigEntry
from .const import CONF_REMOTE_ID
from .entity import RemoteEntity
from .hub import Hub, Remote
from .models import normalize_remote_id


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DogCollarRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    async_add_entities(RemoteIdText(hub, r) for r in hub.remotes.values())


class RemoteIdText(RemoteEntity, TextEntity):
    """The ID its collars listen for. Changing it keeps the collars attached."""

    _attr_translation_key = "remote_id"
    _attr_icon = "mdi:identifier"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: Hub, remote: Remote) -> None:
        super().__init__(hub, remote, CONF_REMOTE_ID)

    @property
    def native_value(self) -> str:
        return self.remote.remote_id

    async def async_set_value(self, value: str) -> None:
        digits = self.remote.model.id_digits
        remote_id = normalize_remote_id(value, digits)
        if remote_id is None:
            raise ServiceValidationError(
                f"A {self.remote.model.name} remote ID has {digits} digits, 0-9 and A-F."
            )
        await self.hub.async_set_remote_id(self.remote, remote_id)
