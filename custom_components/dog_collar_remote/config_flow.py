"""Config flows: the integration, transmitters, collars, and discovered collars.

There is ONE config entry ("Dog Collar Remote"). Transmitters
and collars are both sub-entries of it, and any transmitter can send to any
collar. Ways in:

1. "Add integration → Dog Collar Remote" (async_step_user)
   Pick the ESPHome device that is your first transmitter. That makes the
   config entry, with that transmitter as its first sub-entry. Running it
   again just says it's already set up (use "Add transmitter" instead).

   If the old "jugbow" integration is set up, it offers to move its
   transmitters and collars over instead (async_step_move_over, legacy.py).

2. On the integration page, "Add transmitter" (TransmitterSubentryFlow)
   Pick another ESPHome device running the Dog Collar Remote firmware.

3. On the integration page, "Add collar" (CollarSubentryFlow)
   Type a name, the remote ID and channel, and the safety limits.
   "Reconfigure" on a collar edits the same fields later.

4. On the same page, "Auto-add from remote" (LearnSubentryFlow)
   Listens (on every transmitter) for up to a minute while you press a
   button on the collar's remote, then fills in the remote ID and channel it
   heard and asks for a name and limits. It adds a normal COLLAR sub-entry
   and finishes with "Collar added" (the "learn" type itself never gets
   entries; it exists so the button appears next to "Add collar").

5. Discovered (async_step_integration_discovery)
   When a transmitter hears a remote it doesn't know (and no Learn dialog
   is open), hub.py starts this flow. It shows up as "Discovered" on the
   Integrations page; confirming it asks for a name and limits, then ADDS A
   COLLAR SUB-ENTRY (it doesn't create a new config entry) and finishes
   with "Collar added".
"""

from __future__ import annotations

import asyncio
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
    CONF_MAX_HOLD,
    CONF_MAX_SHOCK,
    CONF_NODE,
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
    LEVEL_MAX,
    MODE_SHOCK,
    SUBENTRY_COLLAR,
    SUBENTRY_LEARN,
    SUBENTRY_TRANSMITTER,
)
from .legacy import async_remove_legacy, legacy_subentries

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
        key=lambda kv: (not kv[1][2], not any(w in f"{kv[1][0]} {kv[1][1]}".lower() for w in ("collar", "jugbow")), kv[1][0].lower()),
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


def normalize_remote_id(text: str) -> str | None:
    """'1a 2b 3c 4d', '0x1A2B3C4D', '1A:2B:3C:4D' -> '1A2B3C4D'; None if invalid."""
    t = text.strip()
    if t[:2].lower() == "0x":
        t = t[2:]
    hexdigits = "".join(c for c in t if c not in " :-")
    if len(hexdigits) != 8 or any(c not in "0123456789abcdefABCDEF" for c in hexdigits):
        return None
    return hexdigits.upper()


@callback
def collar_in_use(
    hass: HomeAssistant, remote_id: str, channel: int, ignore_subentry: str | None = None
) -> str | None:
    """Name of a collar that already uses this remote ID + channel, if any."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        for sid, sub in entry.subentries.items():
            if sid == ignore_subentry or sub.subentry_type != SUBENTRY_COLLAR:
                continue
            if (
                str(sub.data.get(CONF_REMOTE_ID, "")).upper() == remote_id
                and int(sub.data.get(CONF_CHANNEL, 0)) == channel
            ):
                return sub.title
    return None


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
                min=1, max=LEVEL_MAX[MODE_SHOCK], step=1,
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
def _add_collar_subentry(
    hass: HomeAssistant, transmitter: ConfigEntry, remote_id: str, channel: int,
    user_input: dict[str, Any],
) -> None:
    """Add a COLLAR sub-entry under `transmitter` from a name + limits form.

    Used by "Auto-add from remote" and by Discovered, which both run in a flow
    that isn't itself a collar flow, so they add the sub-entry directly.
    Adding it reloads the transmitter, which creates the collar's entities.
    """
    hass.config_entries.async_add_subentry(
        transmitter,
        ConfigSubentry(
            data=MappingProxyType(
                {CONF_REMOTE_ID: remote_id, CONF_CHANNEL: channel, **_clean_limits(user_input)}
            ),
            subentry_type=SUBENTRY_COLLAR,
            title=user_input[CONF_NAME].strip(),
            unique_id=f"{remote_id}_{channel}",
        ),
    )


def _name_and_limits_schema(channel: int) -> vol.Schema:
    """Name (pre-filled "Collar <channel>") + the safety limits, defaults."""
    return vol.Schema(
        {vol.Required(CONF_NAME, default=f"Collar {channel}"): selector.TextSelector()}
        | _limits_schema({})
    )


# =============================================================================
#  The transmitter (main config entry) + discovered collars
# =============================================================================
class DogCollarRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set the integration up; also handles collars discovered by learn mode."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered: dict[str, Any] = {}

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Each type gets its own button on the integration page.

        "transmitter" -> "Add transmitter", "collar" -> "Add collar" (type it
        in), "learn" -> "Auto-add from remote" (press the remote). The last
        two both end up as collar sub-entries.
        """
        return {
            SUBENTRY_TRANSMITTER: TransmitterSubentryFlow,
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
        subs = legacy_subentries(self.hass)
        if user_input is None:
            def names(kind: str) -> str:
                return ", ".join(sorted(s["title"] for s in subs if s["subentry_type"] == kind)) or "-"

            return self.async_show_form(
                step_id="move_over",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "transmitters": names(SUBENTRY_TRANSMITTER),
                    "collars": names(SUBENTRY_COLLAR),
                },
            )
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        # The old entry goes first: it frees the entity IDs for the new entities.
        await async_remove_legacy(self.hass)
        return self.async_create_entry(title=ENTRY_TITLE, data={}, subentries=subs)

    # ---- 5. A collar heard by a transmitter (Discovered) --------------------- ---------------
    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """hub.py heard a remote it doesn't know: offer it as a new collar."""
        remote_id = discovery_info[CONF_REMOTE_ID]
        channel = int(discovery_info[CONF_CHANNEL])
        # One offer per remote+channel. If the user pressed Ignore before, HA
        # aborts here and doesn't ask again.
        await self.async_set_unique_id(f"collar_{remote_id}_{channel}")
        self._abort_if_unique_id_configured()
        if collar_in_use(self.hass, remote_id, channel):
            return self.async_abort(reason="already_configured")

        self._discovered = dict(discovery_info)
        self.context["title_placeholders"] = {"name": f"{remote_id} · channel {channel}"}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the discovered collar, set its limits, and add it."""
        remote_id = self._discovered[CONF_REMOTE_ID]
        channel = int(self._discovered[CONF_CHANNEL])
        transmitter = self.hass.config_entries.async_get_entry(
            self._discovered["transmitter_entry_id"]
        )
        if transmitter is None:
            return self.async_abort(reason="transmitter_gone")

        if user_input is not None:
            if collar_in_use(self.hass, remote_id, channel):
                return self.async_abort(reason="already_configured")
            # Add it as a collar UNDER the transmitter; no new config entry.
            _add_collar_subentry(self.hass, transmitter, remote_id, channel, user_input)
            return self.async_abort(
                reason="collar_added", description_placeholders={"name": user_input[CONF_NAME]}
            )

        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=_name_and_limits_schema(channel),
            description_placeholders={
                "remote_id": remote_id,
                "channel": str(channel),
                "transmitter": self._discovered.get("heard_by", transmitter.title),
            },
        )


# =============================================================================
#  2. Add another transmitter
# =============================================================================
class TransmitterSubentryFlow(ConfigSubentryFlow):
    """'Add transmitter' on the integration page."""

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


# =============================================================================
#  3. Add / edit a collar by hand
# =============================================================================
class CollarSubentryFlow(ConfigSubentryFlow):
    """'Add collar' and 'Reconfigure' on the transmitter's integration page."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """New collar, typed in."""
        return await self._async_form(user_input, current=None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit an existing collar (name, IDs and limits)."""
        return await self._async_form(user_input, current=self._get_reconfigure_subentry())

    async def _async_form(
        self, user_input: dict[str, Any] | None, current: ConfigSubentry | None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        defaults: dict[str, Any] = dict(current.data) if current else {}
        if current:
            defaults[CONF_NAME] = current.title

        if user_input is not None:
            defaults = {**defaults, **user_input}
            remote_id = normalize_remote_id(str(user_input[CONF_REMOTE_ID]))
            channel = int(user_input[CONF_CHANNEL])
            if remote_id is None:
                errors[CONF_REMOTE_ID] = "invalid_remote_id"
            elif collar_in_use(
                self.hass, remote_id, channel, current.subentry_id if current else None
            ):
                errors["base"] = "collar_in_use"
            if not errors:
                data = {CONF_REMOTE_ID: remote_id, CONF_CHANNEL: channel, **_clean_limits(user_input)}
                title = user_input[CONF_NAME].strip()
                if current is None:
                    return self.async_create_entry(
                        title=title, data=data, unique_id=f"{remote_id}_{channel}"
                    )
                return self.async_update_and_abort(
                    self._get_entry(), current, title=title, data=data,
                    unique_id=f"{remote_id}_{channel}",
                )

        schema = {
            vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, "")): selector.TextSelector(),
            vol.Required(
                CONF_REMOTE_ID, default=defaults.get(CONF_REMOTE_ID, "")
            ): selector.TextSelector(),
            vol.Required(CONF_CHANNEL, default=int(defaults.get(CONF_CHANNEL, 1))): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=8, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
        } | _limits_schema(defaults)
        return self.async_show_form(
            step_id="reconfigure" if self.source == SOURCE_RECONFIGURE else "user",
            data_schema=vol.Schema(schema),
            errors=errors,
        )


# =============================================================================
#  4. Learn a collar by pressing its remote
# =============================================================================
class LearnSubentryFlow(ConfigSubentryFlow):
    """'Auto-add from remote' on the transmitter's integration page.

    Steps:
      user           checks the transmitter is running and can hear remotes
      listen         spinner "Press a button on the remote now" (up to
                     LEARN_TIMEOUT s), via a background task in the hub
      nothing_heard  timed out: Submit listens again
      found          heard one: name + limits -> adds a COLLAR sub-entry
    """

    def __init__(self) -> None:
        self._listen_task: asyncio.Task[tuple[str, int] | None] | None = None
        self._heard: tuple[str, int] | None = None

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
        remote_id, channel = self._heard
        placeholders = {"remote_id": remote_id, "channel": str(channel)}

        existing = collar_in_use(self.hass, remote_id, channel)
        if existing:
            return self.async_abort(
                reason="already_learned", description_placeholders={**placeholders, "name": existing}
            )

        if user_input is not None:
            _add_collar_subentry(self.hass, self._transmitter(), remote_id, channel, user_input)
            return self.async_abort(
                reason="collar_added", description_placeholders={"name": user_input[CONF_NAME]}
            )

        return self.async_show_form(
            step_id="found",
            data_schema=_name_and_limits_schema(channel),
            description_placeholders=placeholders,
        )
