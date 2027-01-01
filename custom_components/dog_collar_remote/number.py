"""Per-collar numbers: the level dials, and two of the safety limits.

* Beep level, Vibrate level, Shock level: what the card's dials show and
  change. Each remembers its value across restarts (RestoreNumber). The shock
  dial's top end is the collar's Max shock level, so it can never go past it.
* Max shock level, Longest hold (under Configuration): enforced by the hub,
  for everything that is sent to this collar.
"""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DogCollarRemoteConfigEntry
from .const import (
    CONF_MAX_HOLD,
    CONF_MAX_SHOCK,
    HOLD_LIMIT_CEILING,
    MODE_BEEP,
    MODE_SHOCK,
    MODE_VIBRATE,
    SIGNAL_COLLAR_UPDATED,
)
from .entity import CollarEntity
from .hub import Collar, Hub


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DogCollarRemoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One dial per command that has a level, plus the limits."""
    hub = entry.runtime_data
    entities: list[NumberEntity] = []
    for collar in hub.collars.values():
        entities += [LevelNumber(hub, collar, mode) for mode in collar.remote.model.dials]
        if MODE_SHOCK in collar.modes:
            entities.append(MaxShockNumber(hub, collar))
        entities.append(MaxHoldNumber(hub, collar))
    async_add_entities(entities)


class LevelNumber(CollarEntity, RestoreNumber):
    """The level one command (beep / vibrate / shock) will be sent at."""

    id_platform = "number"
    _attr_native_min_value = 1
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, hub: Hub, collar: Collar, mode: str) -> None:
        self.mode = mode
        self.role = f"{mode}_level"
        super().__init__(hub, collar)
        self._attr_translation_key = f"{mode}_level"
        self._attr_icon = {
            MODE_BEEP: "mdi:volume-high",
            MODE_VIBRATE: "mdi:vibrate",
            MODE_SHOCK: "mdi:flash",
        }[mode]

    @property
    def native_max_value(self) -> float:
        """The model's highest level; for shock, this collar's Max shock level."""
        return self.collar.level_cap(self.mode)

    @property
    def native_value(self) -> float:
        return self.collar.levels[self.mode]

    async def async_added_to_hass(self) -> None:
        """Bring back the level from before the restart (clamped to today's cap)."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self.collar.levels[self.mode] = int(
                max(1, min(last.native_value, self.native_max_value))
            )

    async def async_set_native_value(self, value: float) -> None:
        """The card (or anyone) turned the dial."""
        self.collar.levels[self.mode] = int(max(1, min(value, self.native_max_value)))
        self.async_write_ha_state()
        # Let the collar's sensor (card data) refresh too.
        async_dispatcher_send(self.hass, SIGNAL_COLLAR_UPDATED.format(self.collar.item_id))


class MaxShockNumber(CollarEntity, NumberEntity):
    """No shock above this level is ever sent to this collar."""

    role = CONF_MAX_SHOCK
    id_platform = "number"
    _attr_translation_key = "max_shock"
    _attr_icon = "mdi:flash-alert"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_step = 1

    @property
    def native_max_value(self) -> float:
        return self.collar.remote.model.levels[MODE_SHOCK]

    @property
    def native_value(self) -> float:
        return self.collar.level_cap(MODE_SHOCK)

    async def async_set_native_value(self, value: float) -> None:
        await self.hub.async_set_max_shock(self.collar, int(value))


class MaxHoldNumber(CollarEntity, NumberEntity):
    """A held button stops repeating after this long; 0 = no repeating."""

    role = CONF_MAX_HOLD
    id_platform = "number"
    id_suffix = "longest_hold"
    _attr_translation_key = "max_hold"
    _attr_icon = "mdi:timer-sand"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = HOLD_LIMIT_CEILING
    _attr_native_step = 0.5
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    @property
    def native_value(self) -> float:
        return self.collar.max_hold

    async def async_set_native_value(self, value: float) -> None:
        await self.hub.async_set_max_hold(self.collar, float(value))
