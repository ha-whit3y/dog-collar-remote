"""Config flows: the integration, physical and virtual transmitters, collars.

There is ONE config entry ("Dog Collar Remote"). It holds three kinds of
sub-entry: physical transmitters (ESP32 + radio), virtual transmitters (the
handheld remotes being reproduced) and collars (each belongs to one virtual
transmitter). Ways in:

1. "Add integration → Dog Collar Remote" (async_step_user)
   Pick the ESPHome device that is your first physical transmitter. That makes
   the config entry. Running it again just says it's already set up.

   If the old "jugbow" integration is set up, it offers to move everything
   over instead (async_step_move_over, legacy.py).

2. "Add physical transmitter" (TransmitterSubentryFlow)
   Pick another ESPHome device running the Dog Collar Remote firmware.

3. "Add virtual transmitter" (RemoteSubentryFlow)
   Choose the model of the handheld remote and type its remote ID. For models
   whose collars can be paired from Home Assistant the ID can be left empty: a
   new one is made up, and the collars are paired to it ("Pair collar").

4. "Add collar" (CollarSubentryFlow)
   Choose its virtual transmitter and channel, a name and the safety limits.

   Each of 2-4 can be edited later with "Reconfigure".

5. "Auto-add from remote" (LearnSubentryFlow), the easy way
   Listens (on every physical transmitter) for up to a minute while you press
   a button on the collar's remote, then asks for a name and limits. It adds
   the collar, and the virtual transmitter too if that remote is new. (The
   "learn" type itself never gets entries; it exists so the button appears.)

6. Discovered (async_step_integration_discovery)
   The same, when a remote we don't know is heard at any other time. It shows
   up as "Discovered" on the Integrations page.
"""

from __future__ import annotations

import asyncio
import secrets
from types import MappingProxyType
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_CHANNEL,
    CONF_ESPHOME_ENTRY,
    CONF_KEY,
    CONF_MAX_HOLD,
    CONF_MAX_SHOCK,
    CONF_MODEL,
    CONF_NODE,
    CONF_REMOTE,
    CONF_REMOTE_ID,
    CONF_SHOCK_ENABLED,
    DEFAULT_MAX_HOLD,
    DEFAULT_MAX_SHOCK,
    DEFAULT_SHOCK_ENABLED,
    DOMAIN,
    ENTRY_TITLE,
    FW_SEND,
    HOLD_LIMIT_CEILING,
    LEARN_TIMEOUT,
    SHOCK_CEILING,
    SUBENTRY_COLLAR,
    SUBENTRY_LEARN,
    SUBENTRY_REMOTE,
    SUBENTRY_TRANSMITTER,
)
from .legacy import async_remove_legacy, legacy_subentries
from .models import DT61, MODELS, RemoteModel

# ESPHome stores the device's node name under this key in its config entry.
_ESPHOME_DEVICE_NAME = "device_name"


# =============================================================================
#  Helpers shared by the flows
# =============================================================================
@callback
def esphome_candidates(hass: HomeAssistant) -> dict[str, tuple[str, str, bool]]:
    """Every loaded ESPHome device that isn't a transmitter yet.

    entry_id -> (title, node name with "_", firmware has our send action)
    """
    used = {
        sub.data.get(CONF_ESPHOME_ENTRY)
        for entry in hass.config_entries.async_entries(DOMAIN)
        for sub in entry.subentries.values()
        if sub.subentry_type == SUBENTRY_TRANSMITTER
    }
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


def normalize_remote_id(text: str, digits: int = 8) -> str | None:
    """'1a 2b 3c 4d', '0x1A2B3C4D', '1A:2B:3C:4D' -> '1A2B3C4D'; None if invalid."""
    t = text.strip()
    if t[:2].lower() == "0x":
        t = t[2:]
    hexdigits = "".join(c for c in t if c not in " :-")
    if len(hexdigits) != digits or any(c not in "0123456789abcdefABCDEF" for c in hexdigits):
        return None
    return hexdigits.upper()


# ---- Virtual transmitters: look-ups and creation -------------------------------
@callback
def remote_subentries(entry: ConfigEntry) -> list[ConfigSubentry]:
    """Every virtual transmitter, by name."""
    return sorted(
        (s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_REMOTE),
        key=lambda s: s.title.lower(),
    )


@callback
def find_remote(entry: ConfigEntry, model: str, remote_id: str) -> ConfigSubentry | None:
    """The virtual transmitter with this model and remote ID, if there is one."""
    for sub in remote_subentries(entry):
        if sub.data[CONF_MODEL] == model and sub.data[CONF_REMOTE_ID] == remote_id:
            return sub
    return None


@callback
def free_channel(entry: ConfigEntry, remote_key: str, channels: int) -> int:
    """The first of a remote's channels that no collar uses yet (else 1)."""
    return next((c for c in range(1, channels + 1) if not collar_on(entry, remote_key, c)), 1)


@callback
def collar_on(
    entry: ConfigEntry, remote_key: str, channel: int, ignore_subentry: str | None = None
) -> str | None:
    """Name of the collar on this channel of this virtual transmitter, if any."""
    for sid, sub in entry.subentries.items():
        if (
            sid != ignore_subentry
            and sub.subentry_type == SUBENTRY_COLLAR
            and sub.data.get(CONF_REMOTE) == remote_key
            and int(sub.data.get(CONF_CHANNEL, 0)) == channel
        ):
            return sub.title
    return None


@callback
def heard_collar(
    entry: ConfigEntry, model: RemoteModel, remote_id: str, channel: int
) -> str | None:
    """Name of the collar a heard remote ID + channel already belongs to, if any."""
    remote = find_remote(entry, model.key, remote_id)
    return collar_on(entry, remote.data[CONF_KEY], channel) if remote else None


def remote_data(model: RemoteModel, remote_id: str) -> dict[str, Any]:
    """Stored data of a NEW virtual transmitter (with its own random key)."""
    return {CONF_KEY: secrets.token_hex(8), CONF_MODEL: model.key, CONF_REMOTE_ID: remote_id}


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


def _clean_limits(user_input: dict[str, Any]) -> dict[str, Any]:
    """Store limits with proper types (the number selector returns floats)."""
    return {
        CONF_SHOCK_ENABLED: bool(user_input[CONF_SHOCK_ENABLED]),
        CONF_MAX_SHOCK: int(user_input[CONF_MAX_SHOCK]),
        CONF_MAX_HOLD: float(user_input[CONF_MAX_HOLD]),
    }


@callback
def _add_heard_collar(
    hass: HomeAssistant,
    entry: ConfigEntry,
    model: RemoteModel,
    remote_id: str,
    channel: int,
    user_input: dict[str, Any],
) -> None:
    """Add a collar for a remote that was heard, from a name + limits form.

    If that remote is new, its virtual transmitter is added first. Used by
    "Auto-add from remote" and by Discovered. Adding a sub-entry reloads the
    integration, which creates the devices and entities.
    """
    remote = find_remote(entry, model.key, remote_id)
    if remote is None:
        # Named after the model; a second one of the same model gets its ID too.
        title = model.name
        if any(s.title == title for s in remote_subentries(entry)):
            title = f"{title} ({remote_id})"
        remote = ConfigSubentry(
            data=MappingProxyType(remote_data(model, remote_id)),
            subentry_type=SUBENTRY_REMOTE,
            title=title,
            unique_id=f"{model.key}_{remote_id}",
        )
        hass.config_entries.async_add_subentry(entry, remote)
    key = remote.data[CONF_KEY]
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(
                {CONF_REMOTE: key, CONF_CHANNEL: channel, **_clean_limits(user_input)}
            ),
            subentry_type=SUBENTRY_COLLAR,
            title=user_input[CONF_NAME].strip(),
            unique_id=f"{key}_{channel}",
        ),
    )


def _name_and_limits_schema(channel: int) -> vol.Schema:
    """Name (pre-filled "Collar <channel>") + the safety limits, defaults."""
    return vol.Schema(
        {vol.Required(CONF_NAME, default=f"Collar {channel}"): selector.TextSelector()}
        | _limits_schema({})
    )


# =============================================================================
#  The main config entry + discovered collars
# =============================================================================
class DogCollarRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set the integration up; also handles collars discovered by learn mode."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] = {}
        self._moving: list[dict[str, Any]] | None = None

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Each type gets its own button on the integration page.

        "learn" is "Auto-add from remote" (press the remote); it ends up as a
        collar, plus a virtual transmitter if that remote is new.
        """
        return {
            SUBENTRY_TRANSMITTER: TransmitterSubentryFlow,
            SUBENTRY_REMOTE: RemoteSubentryFlow,
            SUBENTRY_COLLAR: CollarSubentryFlow,
            SUBENTRY_LEARN: LearnSubentryFlow,
        }

    # ---- 1. Set up the integration with its first transmitter ---------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the ESPHome device that is the first transmitter."""
        if self.hass.config_entries.async_entries(DOMAIN, include_ignore=False):
            # More transmitters are added on the integration page.
            return self.async_abort(reason="single_instance_allowed")

        # A setup of the old "jugbow" integration? Offer to move it over.
        if user_input is None and legacy_subentries(self.hass):
            return await self.async_step_move_over()

        candidates = esphome_candidates(self.hass)
        if not candidates:
            return self.async_abort(reason="no_esphome_devices")

        if user_input is not None:
            es_entry_id = user_input[CONF_ESPHOME_ENTRY]
            title, node, _ = candidates[es_entry_id]
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=ENTRY_TITLE,
                data={},
                subentries=[
                    {
                        "subentry_type": SUBENTRY_TRANSMITTER,
                        "title": title,
                        "unique_id": es_entry_id,
                        "data": {CONF_ESPHOME_ENTRY: es_entry_id, CONF_NODE: node},
                    }
                ],
            )

        return self.async_show_form(step_id="user", data_schema=esphome_picker_schema(candidates))

    # ---- 1b. ...or move everything over from the old "jugbow" integration -----
    async def async_step_move_over(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show what will be moved, and do it once confirmed."""
        # The collars' keys are made fresh here, so build the list only once.
        if self._moving is None:
            self._moving = legacy_subentries(self.hass)
        subs = self._moving
        if user_input is None:
            def names(kind: str) -> str:
                return ", ".join(sorted(s["title"] for s in subs if s["subentry_type"] == kind)) or "-"

            return self.async_show_form(
                step_id="move_over",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "transmitters": names(SUBENTRY_TRANSMITTER),
                    "remotes": names(SUBENTRY_REMOTE),
                    "collars": names(SUBENTRY_COLLAR),
                },
            )
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        # The old entry goes first: it frees the entity IDs for the new entities.
        await async_remove_legacy(self.hass)
        return self.async_create_entry(title=ENTRY_TITLE, data={}, subentries=subs)

    # ---- 6. A collar heard by a transmitter (Discovered) ---------------------
    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """hub.py heard a remote it doesn't know: offer it as a new collar."""
        model = MODELS[discovery_info[CONF_MODEL]]
        remote_id = discovery_info[CONF_REMOTE_ID]
        channel = int(discovery_info[CONF_CHANNEL])
        # One offer per remote+channel. If the user pressed Ignore before, HA
        # aborts here and doesn't ask again.
        # (The DT-61's IDs have no model in them: offers made before 3.1.)
        prefix = "" if model is DT61 else f"{model.key}_"
        await self.async_set_unique_id(f"collar_{prefix}{remote_id}_{channel}")
        self._abort_if_unique_id_configured()
        entry = self.hass.config_entries.async_get_entry(discovery_info["transmitter_entry_id"])
        if entry is None or heard_collar(entry, model, remote_id, channel):
            return self.async_abort(reason="already_configured")

        self._discovered = dict(discovery_info)
        self.context["title_placeholders"] = {
            "name": f"{model.name} · channel {channel}"
        }
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the discovered collar, set its limits, and add it."""
        model = MODELS[self._discovered[CONF_MODEL]]
        remote_id = self._discovered[CONF_REMOTE_ID]
        channel = int(self._discovered[CONF_CHANNEL])
        entry = self.hass.config_entries.async_get_entry(self._discovered["transmitter_entry_id"])
        if entry is None:
            return self.async_abort(reason="transmitter_gone")

        if user_input is not None:
            if heard_collar(entry, model, remote_id, channel):
                return self.async_abort(reason="already_configured")
            # Add it to the existing entry; no new config entry.
            _add_heard_collar(self.hass, entry, model, remote_id, channel, user_input)
            return self.async_abort(
                reason="collar_added", description_placeholders={"name": user_input[CONF_NAME]}
            )

        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=_name_and_limits_schema(channel),
            description_placeholders={
                "remote_id": remote_id,
                "channel": str(channel),
                "model": model.full_name,
                "transmitter": self._discovered.get("heard_by", entry.title),
            },
        )


# =============================================================================
#  2. Physical transmitters
# =============================================================================
class TransmitterSubentryFlow(ConfigSubentryFlow):
    """'Add physical transmitter' (and renaming one)."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        candidates = esphome_candidates(self.hass)
        if not candidates:
            return self.async_abort(reason="no_esphome_devices")
        if user_input is not None:
            es_entry_id = user_input[CONF_ESPHOME_ENTRY]
            title, node, _ = candidates[es_entry_id]
            return self.async_create_entry(
                title=title,
                data={CONF_ESPHOME_ENTRY: es_entry_id, CONF_NODE: node},
                unique_id=es_entry_id,
            )
        return self.async_show_form(step_id="user", data_schema=esphome_picker_schema(candidates))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Rename it. (Which ESPHome device it is stays the same.)"""
        current = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(), current, title=user_input[CONF_NAME].strip()
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {vol.Required(CONF_NAME, default=current.title): selector.TextSelector()}
            ),
        )


# =============================================================================
#  3. Virtual transmitters (the handheld remotes being reproduced)
# =============================================================================
class RemoteSubentryFlow(ConfigSubentryFlow):
    """'Add virtual transmitter' and 'Reconfigure' on one."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._async_form(user_input, current=None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self._async_form(user_input, current=self._get_reconfigure_subentry())

    async def _async_form(
        self, user_input: dict[str, Any] | None, current: ConfigSubentry | None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        values: dict[str, Any] = dict(current.data) if current else {}
        if current:
            values[CONF_NAME] = current.title

        if user_input is not None:
            values = {**values, **user_input}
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
            else:
                same = find_remote(self._get_entry(), model.key, remote_id)
                if same and (current is None or same.subentry_id != current.subentry_id):
                    errors["base"] = "remote_in_use"
            if not errors:
                # Name left empty: call it what the model is called.
                title = str(user_input.get(CONF_NAME, "")).strip() or model.name
                unique_id = f"{model.key}_{remote_id}"
                if current is None:
                    return self.async_create_entry(
                        title=title, data=remote_data(model, remote_id), unique_id=unique_id
                    )
                # The key stays, so its collars stay attached.
                data = {**current.data, CONF_MODEL: model.key, CONF_REMOTE_ID: remote_id}
                return self.async_update_and_abort(
                    self._get_entry(), current, title=title, data=data, unique_id=unique_id
                )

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
        return self.async_show_form(
            step_id="reconfigure" if self.source == SOURCE_RECONFIGURE else "user",
            data_schema=vol.Schema(schema),
            errors=errors,
        )


# =============================================================================
#  4. Add / edit a collar by hand
# =============================================================================
class CollarSubentryFlow(ConfigSubentryFlow):
    """'Add collar' and 'Reconfigure' on a collar."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """New collar on an existing virtual transmitter."""
        return await self._async_form(user_input, current=None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit a collar (name, virtual transmitter, channel and limits)."""
        return await self._async_form(user_input, current=self._get_reconfigure_subentry())

    async def _async_form(
        self, user_input: dict[str, Any] | None, current: ConfigSubentry | None
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        remotes = {s.data[CONF_KEY]: s for s in remote_subentries(entry)}
        if not remotes:
            return self.async_abort(reason="no_remotes")

        errors: dict[str, str] = {}
        values: dict[str, Any] = dict(current.data) if current else {}
        if current:
            values[CONF_NAME] = current.title

        if user_input is not None:
            values = {**values, **user_input}
            key = user_input[CONF_REMOTE]
            channel = int(user_input[CONF_CHANNEL])
            if collar_on(entry, key, channel, current.subentry_id if current else None):
                errors["base"] = "collar_in_use"
            else:
                data = {CONF_REMOTE: key, CONF_CHANNEL: channel, **_clean_limits(user_input)}
                title = user_input[CONF_NAME].strip()
                unique_id = f"{key}_{channel}"
                if current is None:
                    return self.async_create_entry(title=title, data=data, unique_id=unique_id)
                return self.async_update_and_abort(
                    entry, current, title=title, data=data, unique_id=unique_id
                )

        # Preselected: its own virtual transmitter, else (new collar, or its
        # own was deleted) the first one.
        chosen = values.get(CONF_REMOTE)
        if chosen not in remotes:
            chosen = next(iter(remotes))
        channels = max(m.channels for m in MODELS.values())
        schema = {
            vol.Required(CONF_NAME, default=values.get(CONF_NAME, "")): selector.TextSelector(),
            vol.Required(CONF_REMOTE, default=chosen): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=k, label=f"{s.title} · {s.data[CONF_REMOTE_ID]}")
                        for k, s in remotes.items()
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_CHANNEL,
                default=int(values.get(CONF_CHANNEL) or free_channel(entry, chosen, channels)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=channels, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
        } | _limits_schema(values)
        return self.async_show_form(
            step_id="reconfigure" if self.source == SOURCE_RECONFIGURE else "user",
            data_schema=vol.Schema(schema),
            errors=errors,
        )


# =============================================================================
#  5. Learn a collar by pressing its remote
# =============================================================================
class LearnSubentryFlow(ConfigSubentryFlow):
    """'Auto-add from remote' on the integration page.

    Steps:
      user           checks the transmitter is running and can hear remotes
      listen         spinner "Press a button on the remote now" (up to
                     LEARN_TIMEOUT s), via a background task in the hub
      nothing_heard  timed out: Submit listens again
      found          heard one: name + limits -> adds the collar, and its
                     virtual transmitter if that remote is new
    """

    def __init__(self) -> None:
        self._listen_task: asyncio.Task[tuple[str, str, int] | None] | None = None
        self._heard: tuple[str, str, int] | None = None

    def _transmitter(self) -> ConfigEntry:
        """The integration's entry (all transmitters listen together)."""
        return self._get_entry()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Make sure there is a running transmitter that can hear remotes."""
        entry = self._transmitter()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        if not entry.runtime_data.can_hear:
            # Firmware without the "Heard packet" sensor (or ESPHome offline).
            return self.async_abort(reason="cannot_hear")
        return await self.async_step_listen()

    async def async_step_listen(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Show a spinner while the hub waits for the next remote press.

        HA calls this step again when the task finishes; then we move on.
        """
        entry = self._transmitter()
        if self._listen_task is None:
            if entry.state is not ConfigEntryState.LOADED:
                return self.async_abort(reason="not_loaded")
            self._listen_task = self.hass.async_create_task(
                entry.runtime_data.async_wait_for_remote(LEARN_TIMEOUT),
                "dog collar learn from remote",
            )
        if not self._listen_task.done():
            return self.async_show_progress(
                step_id="listen",
                progress_action="listen",
                progress_task=self._listen_task,
                description_placeholders={
                    "transmitter": ", ".join(
                        sorted(t.name for t in entry.runtime_data.transmitters.values() if t.heard_entity)
                    ) or entry.title,
                    "seconds": str(LEARN_TIMEOUT),
                },
            )

        # Finished: take the result and clear the task so a retry starts fresh.
        heard = self._listen_task.result()
        self._listen_task = None
        if heard is None:
            return self.async_show_progress_done(next_step_id="nothing_heard")
        self._heard = heard
        return self.async_show_progress_done(next_step_id="found")

    async def async_step_nothing_heard(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Nothing heard in time. Submit = listen again."""
        if user_input is not None:
            return await self.async_step_listen()
        return self.async_show_form(
            step_id="nothing_heard",
            data_schema=vol.Schema({}),
            description_placeholders={"seconds": str(LEARN_TIMEOUT)},
        )

    async def async_step_found(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Heard a remote: name it, set limits, add it as a collar."""
        assert self._heard is not None
        model_key, remote_id, channel = self._heard
        model = MODELS[model_key]
        placeholders = {
            "model": model.full_name, "remote_id": remote_id, "channel": str(channel)
        }

        existing = heard_collar(self._transmitter(), model, remote_id, channel)
        if existing:
            return self.async_abort(
                reason="already_learned", description_placeholders={**placeholders, "name": existing}
            )

        if user_input is not None:
            _add_heard_collar(
                self.hass, self._transmitter(), model, remote_id, channel, user_input
            )
            return self.async_abort(
                reason="collar_added", description_placeholders={"name": user_input[CONF_NAME]}
            )

        return self.async_show_form(
            step_id="found",
            data_schema=_name_and_limits_schema(channel),
            description_placeholders=placeholders,
        )
