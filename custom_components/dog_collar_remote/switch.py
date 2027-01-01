"""Per-collar "Allow shock" switch: while it is off, no shock is ever sent to that collar."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DogCollarRemoteConfigEntry
from .const import CONF_SHOCK_ENABLED, MODE_SHOCK
from .entity import CollarEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DogCollarRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    hub = entry.runtime_data
    async_add_entities(
        AllowShockSwitch(hub, c) for c in hub.collars.values() if MODE_SHOCK in c.modes
    )


class AllowShockSwitch(CollarEntity, SwitchEntity):
    """Kept in the setup (not as a restored state); enforced by the hub."""

    role = CONF_SHOCK_ENABLED
    id_platform = "switch"
    id_suffix = "allow_shock"
    _attr_translation_key = "allow_shock"
    _attr_icon = "mdi:flash-outline"
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool:
        return self.collar.shock_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_set_shock_enabled(self.collar, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Also ends a shock that is being held."""
        await self.hub.async_set_shock_enabled(self.collar, False)
