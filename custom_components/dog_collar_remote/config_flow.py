"""Config flow: every way to add something.

There are up to two config entries (groups): "Physical transmitters" and
"Virtual transmitters" (store.py). Each is made when the first thing goes into
it. After that, adding something puts it into the existing group, and the dialog
ends with a message instead of a new entry.

The "Add device" button (async_step_user) opens a menu:

  Auto-add from remote   (learn)  the easy way: listens on every physical
                         transmitter for up to a minute while you press a button
                         on the collar's remote, then asks for a name and limits.
                         Adds the collar, and its virtual transmitter if new.
  Physical transmitter   pick an ESPHome device running our firmware
  Virtual transmitter    choose the model of the remote and type its remote ID.
                         For models whose collars can be paired from Home
                         Assistant the ID can be left empty: a new one is made
                         up, and the collars are paired to it ("Pair collar").
  Collar                 choose its virtual transmitter, channel, name, limits

With nothing set up yet it goes straight to the first physical transmitter, or,
if the old "jugbow" integration is there, offers to move that over.

Discovered (async_step_integration_discovery): the same as auto-add, when a
remote we don't know is heard at any other time.

Changing things afterwards is done on each device's page (entities, rename,
delete), not here.
"""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_CHANNEL,
    CONF_ESPHOME_ENTRY,
    CONF_GROUP,
    CONF_MAX_HOLD,
    CONF_MAX_SHOCK,
    CONF_MODEL,
    CONF_NODE,
    CONF_PENDING,
    CONF_REMOTE,
    CONF_REMOTE_ID,
    CONF_SHOCK_ENABLED,
    DEFAULT_MAX_HOLD,
    DEFAULT_MAX_SHOCK,
    DEFAULT_SHOCK_ENABLED,
    DOMAIN,
    FW_SEND,
    GROUP_PHYSICAL,
    GROUP_TITLES,
    GROUP_VIRTUAL,
    HOLD_LIMIT_CEILING,
    KIND_COLLARS,
    KIND_REMOTES,
    KIND_TRANSMITTERS,
    LEARN_TIMEOUT,
    SHOCK_CEILING,
)
from .legacy import async_remove_legacy, legacy_items
from .models import MODELS, RemoteModel, normalize_remote_id, offer_id
from .store import (
    add_items,
    async_remove_item_device,
    collar_on,
    find_remote,
    group_entry,
    heard_collar,
    items,
    remove_item,
)

# ESPHome stores the device's node name under this key in its config entry.
_ESPHOME_DEVICE_NAME = "device_name"


# =============================================================================
#  Helpers
# =============================================================================
@callback
def esphome_candidates(hass: HomeAssistant) -> dict[str, tuple[str, str, bool]]:
    """Every loaded ESPHome device that isn't a transmitter yet.

    entry_id -> (title, node name with "_", firmware has our send action)
    """
    used = {d.get(CONF_ESPHOME_ENTRY) for d in items(hass, KIND_TRANSMITTERS).values()}
    out: dict[str, tuple[str, str, bool]] = {}
    for es_entry in hass.config_entries.async_entries("esphome"):
        raw = es_entry.data.get(_ESPHOME_DEVICE_NAME)
        if not raw or es_entry.state is not ConfigEntryState.LOADED or es_entry.entry_id in used:
            continue
        node = str(raw).replace("-", "_")
        has_fw = hass.services.has_service("esphome", f"{node}_{FW_SEND}")
        out[es_entry.entry_id] = (es_entry.title, node, has_fw)
    return out


def esphome_picker_schema(candidates: dict[str, tuple[str, str, bool]]) -> vol.Schema:
    """A list to pick the transmitter's ESPHome device from.

    Order: devices that already run our firmware first, then ones with
    "collar" or "jugbow" in their name (likely a transmitter before its firmware update),
    then the rest alphabetically. The first is preselected.
    """
    ordered = sorted(
        candidates.items(),
        key=lambda kv: (
            not kv[1][2],
            not any(w in f"{kv[1][0]} {kv[1][1]}".lower() for w in ("collar", "jugbow")),
            kv[1][0].lower(),
        ),
    )
    options = [
        selector.SelectOptionDict(
            value=eid,
            label=title if has_fw else f"{title} (no Dog Collar Remote firmware yet)",
        )
        for eid, (title, _node, has_fw) in ordered
    ]
    return vol.Schema(
        {
            vol.Required(CONF_ESPHOME_ENTRY, default=ordered[0][0]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST)
            )
        }
    )


def new_id() -> str:
    """ID of a new item (see store.py)."""
    return secrets.token_hex(8)


@callback
def remote_name(hass: HomeAssistant, model: RemoteModel, remote_id: str) -> str:
    """A new remote is called after its model; a second one of it gets its ID too."""
    taken = {d[CONF_NAME] for d in items(hass, KIND_REMOTES).values()}
    return f"{model.name} ({remote_id})" if model.name in taken else model.name


def _limits_schema(defaults: dict[str, Any]) -> dict:
    """The three safety-limit fields, with `defaults` pre-filled."""
    return {
        vol.Required(
            CONF_SHOCK_ENABLED,
            default=defaults.get(CONF_SHOCK_ENABLED, DEFAULT_SHOCK_ENABLED),
        ): selector.BooleanSelector(),
        vol.Required(
            CONF_MAX_SHOCK, default=defaults.get(CONF_MAX_SHOCK, DEFAULT_MAX_SHOCK)
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=SHOCK_CEILING, step=1,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Required(
            CONF_MAX_HOLD, default=defaults.get(CONF_MAX_HOLD, DEFAULT_MAX_HOLD)
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=HOLD_LIMIT_CEILING, step=0.5,
                unit_of_measurement="s", mode=selector.NumberSelectorMode.BOX,
            )
        ),
    }


def _collar_data(user_input: dict[str, Any], remote: str, channel: int) -> dict[str, Any]:
    """A collar's stored data, with proper types (the number selector returns floats)."""
    return {
        CONF_NAME: user_input[CONF_NAME].strip() or f"Collar {channel}",
        CONF_REMOTE: remote,
        CONF_CHANNEL: channel,
        CONF_SHOCK_ENABLED: bool(user_input[CONF_SHOCK_ENABLED]),
        CONF_MAX_SHOCK: int(user_input[CONF_MAX_SHOCK]),
        CONF_MAX_HOLD: float(user_input[CONF_MAX_HOLD]),
    }


def _name_and_limits_schema(channel: int, values: dict[str, Any] | None = None) -> vol.Schema:
    """Name (pre-filled "Collar <channel>") + the safety limits, defaults."""
    return vol.Schema(
        {vol.Required(CONF_NAME, default=f"Collar {channel}"): selector.TextSelector()}
        | _limits_schema(values or {})
    )


class DogCollarRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Adds transmitters, remotes and collars."""

    VERSION = 2          # 1 = one entry with sub-entries (3.0); see migrate.py

    def __init__(self) -> None:
        self._moving: dict[str, Any] | None = None
        # The remote that was heard: (model key, remote ID, channel), and where.
        self._heard: tuple[str, str, int] | None = None
        self._heard_by = ""
        self._listen_task: asyncio.Task[tuple[str, str, int] | None] | None = None

    # ------------------------------------------------------------------------
    #  Putting things into their group
    # ------------------------------------------------------------------------
    async def _async_add(
        self, group: str, new: dict[str, dict[str, Any]], name: str
    ) -> ConfigFlowResult:
        """Put items into their group; make the group if this is its first."""
        entry = group_entry(self.hass, group)
        if entry is not None:
            if entry.disabled_by:
                return self.async_abort(
                    reason="group_disabled", description_placeholders={"group": entry.title}
                )
            add_items(self.hass, entry, new)
            return self.async_abort(reason="added", description_placeholders={"name": name})
        # Not `raise_on_progress`: another dialog being open is no reason to stop.
        await self.async_set_unique_id(group, raise_on_progress=False)
        return self.async_create_entry(title=GROUP_TITLES[group], data={CONF_GROUP: group, **new})

    async def _async_add_heard(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Add the collar whose remote was heard (and that remote, if it's new)."""
        model_key, remote_id, channel = self._heard
        model = MODELS[model_key]
        new: dict[str, dict[str, Any]] = {}
        remote = find_remote(self.hass, model_key, remote_id)
        if remote is None:
            remote = new_id()
            new[KIND_REMOTES] = {
                remote: {
                    CONF_NAME: remote_name(self.hass, model, remote_id),
                    CONF_MODEL: model_key,
                    CONF_REMOTE_ID: remote_id,
                }
            }
        collar = _collar_data(user_input, remote, channel)
        new[KIND_COLLARS] = {new_id(): collar}
        self._close_offer(model, remote_id, channel)
        return await self._async_add(GROUP_VIRTUAL, new, collar[CONF_NAME])

    @callback
    def _close_offer(self, model: RemoteModel, remote_id: str, channel: int) -> None:
        """This collar is being added: take its Discovered card away, if it has one."""
        offer = offer_id(model, remote_id, channel)
        for flow in self.hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            if flow["flow_id"] != self.flow_id and flow["context"].get("unique_id") == offer:
                self.hass.config_entries.flow.async_abort(flow["flow_id"])

    def _heard_name(self) -> str | None:
        """Name of the collar that the heard remote already belongs to, if any."""
        item_id = heard_collar(self.hass, *self._heard)
        return items(self.hass, KIND_COLLARS)[item_id][CONF_NAME] if item_id else None

    # ------------------------------------------------------------------------
    #  "Add"
    # ------------------------------------------------------------------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if group_entry(self.hass, GROUP_PHYSICAL) or group_entry(self.hass, GROUP_VIRTUAL):
            return self.async_show_menu(
                step_id="user", menu_options=["learn", "collar", "remote", "transmitter"]
            )
        if legacy_items(self.hass):
            return await self.async_step_move_over()
        return await self.async_step_transmitter()

    # ---- ...a physical transmitter ------------------------------------------
    async def async_step_transmitter(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the ESPHome device that is the transmitter."""
        candidates = esphome_candidates(self.hass)
        if not candidates:
            return self.async_abort(
                reason="no_more_esphome" if items(self.hass, KIND_TRANSMITTERS) else "no_esphome_devices"
            )
        # (It may have been added in another dialog meanwhile: ask again.)
        if user_input is not None and user_input[CONF_ESPHOME_ENTRY] in candidates:
            es_entry_id = user_input[CONF_ESPHOME_ENTRY]
            title, node, _ = candidates[es_entry_id]
            data = {CONF_NAME: title, CONF_ESPHOME_ENTRY: es_entry_id, CONF_NODE: node}
            return await self._async_add(
                GROUP_PHYSICAL, {KIND_TRANSMITTERS: {new_id(): data}}, title
            )
        return self.async_show_form(
            step_id="transmitter", data_schema=esphome_picker_schema(candidates)
        )

    # ---- ...a virtual transmitter --------------------------------------------
    async def async_step_remote(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the model of the handheld remote and type its ID."""
        errors: dict[str, str] = {}
        values = user_input or {}
        if user_input is not None:
            model = MODELS[user_input[CONF_MODEL]]
            typed = str(user_input.get(CONF_REMOTE_ID) or "").strip()
            if typed:
                remote_id = normalize_remote_id(typed, model.id_digits)
            elif model.can_pair:
                # A remote of our own: the collars are then paired to it.
                remote_id = f"{secrets.randbelow(16**model.id_digits - 1) + 1:0{model.id_digits}X}"
            else:
                remote_id = None
            if remote_id is None:
                errors[CONF_REMOTE_ID] = "invalid_remote_id"
            elif find_remote(self.hass, model.key, remote_id):
                errors["base"] = "remote_in_use"
            else:
                name = str(user_input.get(CONF_NAME) or "").strip() or remote_name(
                    self.hass, model, remote_id
                )
                data = {CONF_NAME: name, CONF_MODEL: model.key, CONF_REMOTE_ID: remote_id}
                return await self._async_add(GROUP_VIRTUAL, {KIND_REMOTES: {new_id(): data}}, name)

        models = [
            # With every brand it's sold under, so people find theirs.
            selector.SelectOptionDict(value=m.key, label=m.full_name)
            for m in MODELS.values()
        ]
        schema = {
            vol.Required(
                CONF_MODEL, default=values.get(CONF_MODEL, models[0]["value"])
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(options=models, mode=selector.SelectSelectorMode.DROPDOWN)
            ),
            vol.Optional(
                CONF_REMOTE_ID, description={"suggested_value": values.get(CONF_REMOTE_ID, "")}
            ): selector.TextSelector(),
            vol.Optional(
                CONF_NAME, description={"suggested_value": values.get(CONF_NAME, "")}
            ): selector.TextSelector(),
        }
        return self.async_show_form(step_id="remote", data_schema=vol.Schema(schema), errors=errors)

    # ---- ...a collar -----------------------------------------------------------
    async def async_step_collar(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A collar on an existing virtual transmitter."""
        remotes = dict(
            sorted(items(self.hass, KIND_REMOTES).items(), key=lambda kv: kv[1][CONF_NAME].lower())
        )
        if not remotes:
            return self.async_abort(reason="no_remotes")

        def free(item_id: str) -> int | None:
            """Its first channel without a collar."""
            model = MODELS.get(remotes[item_id][CONF_MODEL])
            for c in range(1, (model.channels if model else 1) + 1):
                if not collar_on(self.hass, item_id, c):
                    return c
            return None

        errors: dict[str, str] = {}
        values = user_input or {}
        chosen = values.get(CONF_REMOTE)
        if chosen not in remotes:
            # Suggest one that still has a free channel.
            chosen = next((i for i in remotes if free(i)), next(iter(remotes)))
        elif user_input is not None:
            channel = int(user_input[CONF_CHANNEL])
            remote = remotes[chosen]
            model = MODELS.get(remote[CONF_MODEL])
            if model is not None and channel > model.channels:
                errors[CONF_CHANNEL] = "no_such_channel"
            elif collar_on(self.hass, chosen, channel):
                errors["base"] = "collar_in_use"
            else:
                collar = _collar_data(user_input, chosen, channel)
                if model is not None:
                    self._close_offer(model, remote[CONF_REMOTE_ID], channel)
                return await self._async_add(
                    GROUP_VIRTUAL, {KIND_COLLARS: {new_id(): collar}}, collar[CONF_NAME]
                )

        channels = max(m.channels for m in MODELS.values())
        schema = {
            vol.Required(CONF_NAME, default=values.get(CONF_NAME, "")): selector.TextSelector(),
            vol.Required(CONF_REMOTE, default=chosen): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=i, label=f"{d[CONF_NAME]} · {d[CONF_REMOTE_ID]}"
                        )
                        for i, d in remotes.items()
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_CHANNEL, default=int(values.get(CONF_CHANNEL) or free(chosen) or 1)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=channels, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
        } | _limits_schema(values)
        return self.async_show_form(step_id="collar", data_schema=vol.Schema(schema), errors=errors)

    # ---- ...by pressing its remote ("Auto-add from remote") --------------------
    async def async_step_learn(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show a spinner while the hub waits for the next remote press.

        HA calls this step again when the task finishes; then we move on.
        """
        hub = self.hass.data.get(DOMAIN)
        if self._listen_task is None:
            if hub is None or not hub.listening:
                # None, none online, or firmware without the "Heard packet" sensor.
                return self.async_abort(reason="cannot_hear")
            self._listen_task = self.hass.async_create_task(
                hub.async_wait_for_remote(LEARN_TIMEOUT), "dog collar learn from remote"
            )
        if not self._listen_task.done():
            return self.async_show_progress(
                step_id="learn",
                progress_action="listen",
                progress_task=self._listen_task,
                description_placeholders={
                    "transmitter": ", ".join(
                        sorted(t.name for t in hub.listening)
                    ),
                    "seconds": str(LEARN_TIMEOUT),
                },
            )

        # Finished: take the result and clear the task so a retry starts fresh.
        self._heard = self._listen_task.result()
        self._listen_task = None
        return self.async_show_progress_done(
            next_step_id="nothing_heard" if self._heard is None else "found"
        )

    async def async_step_nothing_heard(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Nothing heard in time. Submit = listen again."""
        if user_input is not None:
            return await self.async_step_learn()
        return self.async_show_form(
            step_id="nothing_heard",
            data_schema=vol.Schema({}),
            description_placeholders={"seconds": str(LEARN_TIMEOUT)},
        )

    async def async_step_found(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Heard a remote: name it, set limits, add it as a collar."""
        return await self._async_heard_form("found", user_input)

    async def _async_heard_form(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        model_key, remote_id, channel = self._heard
        placeholders = {
            "model": MODELS[model_key].full_name,
            "remote_id": remote_id,
            "channel": str(channel),
            "transmitter": self._heard_by,
        }
        if existing := self._heard_name():
            return self.async_abort(
                reason="already_learned", description_placeholders={**placeholders, "name": existing}
            )
        if user_input is not None:
            return await self._async_add_heard(user_input)
        return self.async_show_form(
            step_id=step_id,
            data_schema=_name_and_limits_schema(channel),
            description_placeholders=placeholders,
        )

    # ------------------------------------------------------------------------
    #  Discovered: a transmitter heard a remote we don't know
    # ------------------------------------------------------------------------
    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """hub.py heard it: offer it as a new collar."""
        model = MODELS[discovery_info[CONF_MODEL]]
        remote_id = discovery_info[CONF_REMOTE_ID]
        channel = int(discovery_info[CONF_CHANNEL])
        # One offer per remote+channel. If the user pressed Ignore before, HA
        # aborts here and doesn't ask again.
        await self.async_set_unique_id(offer_id(model, remote_id, channel))
        self._abort_if_unique_id_configured()
        self._heard = (model.key, remote_id, channel)
        self._heard_by = discovery_info["heard_by"]
        self.context["title_placeholders"] = {
            "name": f"{model.name} · channel {channel} (remote {remote_id})"
        }
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the discovered collar, set its limits, and add it."""
        return await self._async_heard_form("discovery_confirm", user_input)

    # ------------------------------------------------------------------------
    #  Moving an older setup over (migrate.py, legacy.py)
    # ------------------------------------------------------------------------
    async def async_step_move_over(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Found the old "jugbow" integration: show what will be moved, and do it."""
        # The new items' IDs are made here, so build the list only once.
        if self._moving is None:
            self._moving = legacy_items(self.hass)
        if user_input is None:
            def names(kind: str) -> str:
                return ", ".join(sorted(d[CONF_NAME] for d in self._moving[kind].values())) or "-"

            return self.async_show_form(
                step_id="move_over",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "transmitters": names(KIND_TRANSMITTERS),
                    "remotes": names(KIND_REMOTES),
                    "collars": names(KIND_COLLARS),
                },
            )
        await self.async_set_unique_id(GROUP_VIRTUAL, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        # The old entry goes first: it frees the entity IDs for the new entities.
        await async_remove_legacy(self.hass)
        return self.async_create_entry(
            title=GROUP_TITLES[GROUP_VIRTUAL],
            data={
                CONF_GROUP: GROUP_VIRTUAL,
                KIND_REMOTES: self._moving[KIND_REMOTES],
                KIND_COLLARS: self._moving[KIND_COLLARS],
                CONF_PENDING: self._moving[KIND_TRANSMITTERS],
            },
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """The transmitters that were set aside get their own group."""
        # The same ESP32 may have been added by hand meanwhile. Keep the old
        # item: its device and entity are the ones in use.
        again = {d.get(CONF_ESPHOME_ENTRY) for d in import_data[KIND_TRANSMITTERS].values()}
        for item_id, data in items(self.hass, KIND_TRANSMITTERS).items():
            if data.get(CONF_ESPHOME_ENTRY) in again and item_id not in import_data[KIND_TRANSMITTERS]:
                remove_item(self.hass, KIND_TRANSMITTERS, item_id)
                async_remove_item_device(self.hass, item_id)
        return await self._async_add(GROUP_PHYSICAL, import_data, "")
