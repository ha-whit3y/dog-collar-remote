"""The hub: everything that talks to the ESPHome firmware.

One Hub exists for the integration's config entry ("Dog Collar
Remote"). It holds any number of each, all as sub-entries:

* Transmitter: a PHYSICAL transmitter (ESP32 + radio board);
* Remote:      a VIRTUAL transmitter, the handheld remote being reproduced
               (its model from models.py, and its remote ID);
* Collar:      belongs to one virtual transmitter, on one of its channels.

Any physical transmitter can send for any virtual one (e.g. use the one in the
room the dog is in). Below, plain "transmitter" means the physical one. The Hub:

* knows each transmitter's ESPHome node name, so it can call that
  firmware's API actions (esphome.<node>_send / _release / _stop);
* knows every collar, with its remote, channel and SAFETY LIMITS — the
  limits are enforced here, before anything reaches a radio, whichever
  transmitter sends;
* remembers each collar's three levels (the number entities keep it updated);
* watches every transmitter's "Heard packet" sensor and, when a remote it
  doesn't know yet is pressed near any of them, offers that collar on the
  Integrations page;
* lets the "Auto-add from remote" flow wait for the next remote press
  (async_wait_for_remote), heard by any transmitter.

Which transmitter sends:
* press:   the one asked for (the card's transmitter dropdown), else the
           first transmitter by name;
* release: the one the collar was last sent through (that's the one
           repeating), else every transmitter;
* stop:    a Stop (Beep 1) through the collar's last transmitter, and a
           release on every other one, so nothing keeps repeating anywhere.

Entities and services never call ESPHome directly; they all go through
Hub.async_press / async_release / async_stop, so the rules live in one place.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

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
    EVENT_SENT,
    FW_RELEASE,
    FW_SEND,
    FW_STOP,
    FW_TRANSMIT,
    HEARD_SENSOR_NAME,
    MODE_BEEP,
    MODE_SHOCK,
    MODES,
    PAIR_SECONDS,
    RADIO_SENSOR_NAME,
    SIGNAL_COLLAR_UPDATED,
    SIGNAL_TRANSMITTER_UPDATED,
    SUBENTRY_COLLAR,
    SUBENTRY_REMOTE,
    SUBENTRY_TRANSMITTER,
)
from .models import MODELS, RemoteModel, model_for_protocol

_LOGGER = logging.getLogger(__name__)


# =============================================================================
#  Virtual transmitters (the handheld remotes being reproduced)
# =============================================================================
@dataclass
class Remote:
    """One handheld remote we imitate, built from its sub-entry."""

    subentry_id: str
    name: str
    key: str                          # what its collars point at
    model: RemoteModel                # what it and its collars can do
    remote_id: str                    # the ID it sends, e.g. "1A2B3C4D"
    device_id: str | None = None      # its device in HA (set by __init__.py)


def remote_from_subentry(subentry_id: str, title: str, data: dict[str, Any]) -> Remote | None:
    """Build a Remote; None if this version doesn't know its model (downgrade)."""
    model = MODELS.get(data[CONF_MODEL])
    if model is None:
        _LOGGER.error("%s: unknown remote model '%s'", title, data[CONF_MODEL])
        return None
    return Remote(
        subentry_id=subentry_id,
        name=title,
        key=str(data[CONF_KEY]),
        model=model,
        remote_id=str(data[CONF_REMOTE_ID]).upper(),
    )


# =============================================================================
#  Collars
# =============================================================================
@dataclass
class Collar:
    """One collar, built from its sub-entry plus live state.

    The sub-entry (stored by HA) holds what the user configured: name, virtual
    transmitter, channel and limits. Everything else here is runtime state.
    """

    subentry_id: str
    name: str
    remote: Remote                    # the virtual transmitter it belongs to
    channel: int
    shock_enabled: bool
    max_shock: int
    max_hold: float
    # Current level per mode. The number entities restore and update these.
    levels: dict[str, int] = field(default_factory=dict)
    # "Beep 3" style text and time of the last command sent to THIS collar.
    last_sent: str | None = None
    last_sent_at: Any = None
    # Sub-entry ID of the transmitter that last sent to this collar (the one
    # that may still be repeating a held command).
    last_transmitter: str | None = None
    # Entity IDs of this collar's entities, keyed by a short role name
    # ("beep_level", "beep", "stop", ...). Filled in as entities are added, and
    # published to the card through the collar sensor's attributes.
    entity_ids: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.levels = {mode: 1 for mode in self.remote.model.dials} | self.levels

    @property
    def remote_id(self) -> str:
        return self.remote.remote_id

    @property
    def modes(self) -> tuple[str, ...]:
        """The commands this collar has (from its remote's model)."""
        return self.remote.model.modes

    def level_cap(self, mode: str) -> int:
        """Highest level this collar may receive for `mode`.

        Beep and vibrate are limited only by what the model accepts; shock is
        limited by this collar's own Max shock level as well.
        """
        top = self.remote.model.levels[mode]
        if mode == MODE_SHOCK:
            return max(1, min(self.max_shock, top))
        return top


def collar_from_subentry(
    subentry_id: str, title: str, data: dict[str, Any], remote: Remote
) -> Collar:
    """Build a Collar from a stored sub-entry, filling defaults for old data."""
    return Collar(
        subentry_id=subentry_id,
        name=title,
        remote=remote,
        channel=int(data[CONF_CHANNEL]),
        shock_enabled=bool(data.get(CONF_SHOCK_ENABLED, DEFAULT_SHOCK_ENABLED)),
        max_shock=int(data.get(CONF_MAX_SHOCK, DEFAULT_MAX_SHOCK)),
        max_hold=float(data.get(CONF_MAX_HOLD, DEFAULT_MAX_HOLD)),
    )


# =============================================================================
#  Physical transmitters
# =============================================================================
@dataclass
class Transmitter:
    """One ESP32 + radio running the Dog Collar Remote firmware, built from its sub-entry."""

    subentry_id: str
    name: str
    node: str                         # ESPHome node name when added, "-" -> "_"
    esphome_entry_id: str | None      # its config entry in the ESPHome integration
    # Found at start-up among the ESPHome device's entities:
    heard_entity: str | None = None   # "Heard packet" (learn-mode feed)
    radio_entity: str | None = None   # "Radio" (firmware 3.0+: the chip name)
    radio_chip: str | None = None     # e.g. "SX127x", once the firmware reports it
    device_id: str | None = None      # its device in HA (set by __init__.py)
    online: bool = False              # its firmware entities are available
    unsubs: list[Callable[[], None]] = field(default_factory=list)

    @property
    def status_entity(self) -> str | None:
        """An entity whose availability tells whether the firmware is online."""
        return self.radio_entity or self.heard_entity


def transmitter_from_subentry(subentry_id: str, title: str, data: dict[str, Any]) -> Transmitter:
    return Transmitter(
        subentry_id=subentry_id,
        name=title,
        node=str(data[CONF_NODE]),
        esphome_entry_id=data.get(CONF_ESPHOME_ENTRY),
    )


# =============================================================================
#  The hub
# =============================================================================
class Hub:
    """All transmitters and all collars of the integration's one entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        # subentry_id -> Transmitter / Remote / Collar
        self.transmitters: dict[str, Transmitter] = {
            sid: transmitter_from_subentry(sid, sub.title, dict(sub.data))
            for sid, sub in entry.subentries.items()
            if sub.subentry_type == SUBENTRY_TRANSMITTER
        }
        self.remotes: dict[str, Remote] = {}
        self.collars: dict[str, Collar] = {}
        for sid, sub in entry.subentries.items():
            if sub.subentry_type == SUBENTRY_REMOTE:
                remote = remote_from_subentry(sid, sub.title, dict(sub.data))
                if remote is not None:
                    self.remotes[sid] = remote
        by_key = {r.key: r for r in self.remotes.values()}
        for sid, sub in entry.subentries.items():
            if sub.subentry_type != SUBENTRY_COLLAR:
                continue
            issue = f"orphan_collar_{sid}"
            remote = by_key.get(sub.data.get(CONF_REMOTE))
            if remote is not None:
                self.collars[sid] = collar_from_subentry(sid, sub.title, dict(sub.data), remote)
                ir.async_delete_issue(hass, DOMAIN, issue)
                continue
            # Its virtual transmitter was deleted. Keep the collar's settings,
            # but don't use it until it is given another one.
            ir.async_create_issue(
                hass, DOMAIN, issue,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="orphan_collar",
                translation_placeholders={"name": sub.title},
            )
        # Issues about collars that have been deleted since.
        for domain, issue in list(ir.async_get(hass).issues):
            if domain == DOMAIN and issue.startswith("orphan_collar_"):
                if issue.removeprefix("orphan_collar_") not in entry.subentries:
                    ir.async_delete_issue(hass, DOMAIN, issue)
        # The collar that was sent to most recently, for "Stop" with no target.
        self.last_collar_id: str | None = None
        # "Auto-add from remote" flows currently listening. Each is a Future that
        # gets (model key, remote_id, channel) from the next packet any transmitter hears.
        self._remote_waiters: list[asyncio.Future[tuple[str, str, int]]] = []

    # ------------------------------------------------------------------------
    #  Lifecycle
    # ------------------------------------------------------------------------
    @callback
    def async_start(self) -> None:
        """Start following every transmitter's firmware entities.

        They are looked up fresh each time (by name among the ESPHome device's
        entities), so they're found even if the firmware was updated after the
        transmitter was added.
        """
        for tx in self.transmitters.values():
            self._start_transmitter(tx)

    @callback
    def _find_esphome_entity(self, tx: Transmitter, name: str, unique_suffix: str) -> str | None:
        """Entity ID of one of a transmitter's firmware sensors, by name or unique ID."""
        if not tx.esphome_entry_id:
            return None
        for ent in er.async_entries_for_config_entry(er.async_get(self.hass), tx.esphome_entry_id):
            if (ent.original_name or "") == name or ent.unique_id.endswith(unique_suffix):
                return ent.entity_id
        return None

    @callback
    def _refresh_node(self, tx: Transmitter) -> None:
        """Use the ESPHome device's current name, in case it was renamed."""
        es_entry = self.hass.config_entries.async_get_entry(tx.esphome_entry_id or "")
        if es_entry is not None and (name := es_entry.data.get("device_name")):
            tx.node = str(name).replace("-", "_")

    @callback
    def _start_transmitter(self, tx: Transmitter) -> None:
        """Follow one transmitter: learn-mode feed, radio chip, online status."""
        self._refresh_node(tx)
        tx.heard_entity = self._find_esphome_entity(tx, HEARD_SENSOR_NAME, "heard_packet")
        tx.radio_entity = self._find_esphome_entity(tx, RADIO_SENSOR_NAME, "-radio")

        if tx.heard_entity is None:
            _LOGGER.info(
                "Learn mode is off for %s: no '%s' sensor (needs Dog Collar Remote firmware 2.0+)",
                tx.name, HEARD_SENSOR_NAME,
            )
        else:
            @callback
            def _heard(event: Event[EventStateChangedData], tx: Transmitter = tx) -> None:
                self._async_heard_changed(tx, event)

            tx.unsubs.append(async_track_state_change_event(self.hass, [tx.heard_entity], _heard))

        watch = [e for e in (tx.radio_entity, tx.heard_entity) if e]
        if watch:
            @callback
            def _status(_event=None, tx: Transmitter = tx) -> None:
                self._async_update_status(tx)

            _status()
            tx.unsubs.append(async_track_state_change_event(self.hass, watch, _status))

    @callback
    def _async_update_status(self, tx: Transmitter) -> None:
        """Online / radio chip from the firmware's sensors; update the device model."""
        state = self.hass.states.get(tx.status_entity) if tx.status_entity else None
        tx.online = state is not None and state.state != "unavailable"
        if tx.radio_entity:
            radio = self.hass.states.get(tx.radio_entity)
            chip = radio.state if radio else ""
            if chip and chip not in ("unknown", "unavailable"):
                tx.radio_chip = chip
                device = dr.async_get(self.hass).async_get(tx.device_id) if tx.device_id else None
                model = f"ESP32 + {chip} transmitter"
                if device and device.model != model:
                    dr.async_get(self.hass).async_update_device(device.id, model=model)
        async_dispatcher_send(self.hass, SIGNAL_TRANSMITTER_UPDATED.format(tx.subentry_id))

    @callback
    def async_stop_listening(self) -> None:
        """Undo async_start (called when the entry unloads)."""
        for tx in self.transmitters.values():
            for unsub in tx.unsubs:
                unsub()
            tx.unsubs.clear()

    # ------------------------------------------------------------------------
    #  Talking to a transmitter's firmware
    # ------------------------------------------------------------------------
    def get_transmitter(self, subentry_id: str | None = None) -> Transmitter:
        """The transmitter asked for, else the first one by name."""
        if subentry_id is not None:
            tx = self.transmitters.get(subentry_id)
            if tx is None:
                raise ServiceValidationError("That transmitter no longer exists.")
            return tx
        if not self.transmitters:
            raise ServiceValidationError(
                "No transmitter is set up. Add one on the integration page (Add transmitter)."
            )
        return sorted(self.transmitters.values(), key=lambda t: t.name.lower())[0]

    async def _async_call_fw(self, tx: Transmitter, action: str, data: dict[str, Any]) -> None:
        """Call one firmware API action, with a readable error if it's missing."""
        self._refresh_node(tx)
        service = f"{tx.node}_{action}"
        if not self.hass.services.has_service("esphome", service):
            if action == FW_TRANSMIT and self.hass.services.has_service(
                "esphome", f"{tx.node}_{FW_SEND}"
            ):
                raise HomeAssistantError(
                    f"{tx.name} needs newer firmware for this kind of collar (3.3 or later). "
                    "Install it again from the ESPHome Device Builder."
                )
            # Either the transmitter is offline / not set up in ESPHome, or it
            # still runs old (pre-2.0) firmware without these actions.
            raise HomeAssistantError(
                f"{tx.name} isn't reachable (no esphome.{service} action). "
                "Check that it is online and running Dog Collar Remote firmware 2.0 or newer."
            )
        await self.hass.services.async_call("esphome", service, data, blocking=True)

    async def _async_release_all(self, except_id: str | None = None) -> None:
        """Release on every transmitter (but one); offline ones are skipped."""
        for tx in self.transmitters.values():
            if tx.subentry_id == except_id:
                continue
            try:
                await self._async_call_fw(tx, FW_RELEASE, {})
            except HomeAssistantError as err:
                _LOGGER.debug("Release skipped on %s: %s", tx.name, err)

    # ------------------------------------------------------------------------
    #  The three things the UI can do: press, release, stop
    # ------------------------------------------------------------------------
    def get_collar(self, subentry_id: str) -> Collar:
        """Look a collar up, or explain why it can't be used."""
        collar = self.collars.get(subentry_id)
        if collar is None:
            raise ServiceValidationError("That collar no longer exists.")
        return collar

    async def async_press(
        self,
        subentry_id: str,
        mode: str,
        level: int | None = None,
        hold: bool = False,
        transmitter_id: str | None = None,
    ) -> None:
        """A command button went DOWN.

        Sends the command right away through `transmitter_id` (or the first
        transmitter). If `hold` is true the firmware keeps re-sending it at the
        remote's own repeat rate until async_release() (button up) — or until
        this collar's Max hold time runs out, whichever comes first. A quick tap
        = press + release before the first repeat = exactly one packet, just
        like the real remote.
        """
        collar = self.get_collar(subentry_id)
        tx = self.get_transmitter(transmitter_id)
        if mode not in MODES:
            raise ServiceValidationError(f"Unknown mode '{mode}'.")
        if mode not in collar.modes:
            raise ServiceValidationError(
                f"{collar.name} has no {mode} ({collar.remote.model.name})."
            )

        # ---- Safety limits: checked HERE, per collar, whatever the transmitter
        if mode == MODE_SHOCK and not collar.shock_enabled:
            raise ServiceValidationError(
                f"Shock is turned off for {collar.name}. "
                "Turn it on in the collar's settings on the integration page."
            )
        if mode not in collar.remote.model.dials:
            level = 0                                    # this command has no level
        else:
            if level is None:
                level = collar.levels.get(mode, 1)       # the level the dial shows
            level = max(1, min(int(level), collar.level_cap(mode)))
        hold_s = collar.max_hold if hold else 0.0    # 0 = send once, no repeat

        # A collar switched to another transmitter mid-hold: make sure the old
        # one stops repeating to it.
        if collar.last_transmitter and collar.last_transmitter != tx.subentry_id:
            old = self.transmitters.get(collar.last_transmitter)
            if old is not None:
                try:
                    await self._async_call_fw(old, FW_RELEASE, {})
                except HomeAssistantError:
                    pass

        await self._async_send(tx, collar, mode, level, hold_s)
        self._async_record_sent(
            collar, tx, f"{mode.capitalize()} {level}" if level else mode.capitalize()
        )

    async def _async_send(
        self, tx: Transmitter, collar: Collar, mode: str, level: int, hold_s: float
    ) -> None:
        """Hand one command to the firmware, in the collar's own protocol."""
        data = {
            "remote_id": collar.remote_id,
            "channel": collar.channel,
            "mode": mode,
            "level": level,
            "hold_seconds": hold_s,
        }
        if protocol := collar.remote.model.protocol:
            await self._async_call_fw(tx, FW_TRANSMIT, {"protocol": protocol, **data})
        else:
            await self._async_call_fw(tx, FW_SEND, data)

    async def async_pair(self, subentry_id: str, transmitter_id: str | None = None) -> None:
        """Program a collar that is in pairing mode to this collar's remote ID and channel.

        Such a collar learns from the first command it hears, so a few seconds
        of beeps are sent. Nothing stronger: the collar may be on a dog.
        """
        collar = self.get_collar(subentry_id)
        if not collar.remote.model.can_pair:
            raise ServiceValidationError(
                f"{collar.remote.model.name} collars can't be paired from Home Assistant."
            )
        tx = self.get_transmitter(transmitter_id)
        await self._async_send(tx, collar, MODE_BEEP, 0, PAIR_SECONDS)
        self._async_record_sent(collar, tx, "Pair")

    async def async_release(
        self, subentry_id: str | None = None, transmitter_id: str | None = None
    ) -> None:
        """A command button went UP: stop repeating (nothing else is sent).

        Goes to the transmitter asked for, else the one this collar was last
        sent through, else every transmitter.
        """
        target = transmitter_id
        if target is None and subentry_id in self.collars:
            target = self.collars[subentry_id].last_transmitter
        if target is not None and target in self.transmitters:
            await self._async_call_fw(self.transmitters[target], FW_RELEASE, {})
        else:
            await self._async_release_all()

    async def async_stop(
        self, subentry_id: str | None = None, transmitter_id: str | None = None
    ) -> None:
        """STOP: cancel every repeat and interrupt the collar with a Beep 1.

        The collar drops whatever it's doing when a new packet arrives, so a
        short beep is the quickest way to end a vibrate or shock early. The
        beep goes through one transmitter (the one asked for, else the
        collar's last one, else the first); every other transmitter gets a
        release, so nothing keeps repeating anywhere.
        """
        target_id = subentry_id or self.last_collar_id
        if target_id is None or target_id not in self.collars:
            # Nothing sent yet: just make sure nothing is repeating.
            await self._async_release_all()
            return
        collar = self.collars[target_id]
        tx = self.get_transmitter(transmitter_id or collar.last_transmitter)
        if collar.remote.model.protocol:
            await self._async_send(tx, collar, "stop", 0, 0.0)
        else:
            await self._async_call_fw(
                tx, FW_STOP, {"remote_id": collar.remote_id, "channel": collar.channel}
            )
        await self._async_release_all(except_id=tx.subentry_id)
        self._async_record_sent(collar, tx, "Stop")

    @callback
    def _async_record_sent(self, collar: Collar, tx: Transmitter, text: str) -> None:
        """Remember what went out (and how), tell the collar's entities and the bus."""
        collar.last_sent = text
        collar.last_sent_at = dt_util.utcnow()
        collar.last_transmitter = tx.subentry_id
        self.last_collar_id = collar.subentry_id
        async_dispatcher_send(self.hass, SIGNAL_COLLAR_UPDATED.format(collar.subentry_id))
        self.hass.bus.async_fire(
            EVENT_SENT,
            {
                "collar": collar.name,
                "subentry_id": collar.subentry_id,
                "command": text,
                "remote": collar.remote.name,
                "transmitter": tx.name,
            },
        )

    # ------------------------------------------------------------------------
    #  "Auto-add from remote": wait for the next press
    # ------------------------------------------------------------------------
    @property
    def can_hear(self) -> bool:
        """True if at least one transmitter's firmware has a "Heard packet" sensor."""
        return any(tx.heard_entity for tx in self.transmitters.values())

    async def async_wait_for_remote(self, timeout: float) -> tuple[str, str, int] | None:
        """Wait up to `timeout` seconds for any remote to be pressed near any transmitter.

        Returns (model key, remote_id, channel) of the first packet heard, or None if
        nothing was heard in time. While a flow is waiting, the automatic
        "Discovered" offer is held back so the same press doesn't show up
        twice (once in the dialog, once as a Discovered card).
        """
        fut: asyncio.Future[tuple[str, str, int]] = self.hass.loop.create_future()
        self._remote_waiters.append(fut)
        try:
            async with asyncio.timeout(timeout):
                return await fut
        except TimeoutError:
            return None
        finally:
            # Always unregister, whether it was answered, timed out or the
            # dialog was closed (the task is cancelled then).
            if fut in self._remote_waiters:
                self._remote_waiters.remove(fut)

    # ------------------------------------------------------------------------
    #  Learn mode -> "New collar found" on the Integrations page
    # ------------------------------------------------------------------------
    @callback
    def _async_heard_changed(self, tx: Transmitter, event: Event[EventStateChangedData]) -> None:
        """A transmitter heard a remote. Offer it if it's a collar we don't know.

        The firmware's "Heard packet" sensor reads
            REMOTEID|channel|mode|level|counter[|protocol]
            e.g. 1A2B3C4D|1|beep|3|17   or   1A2B|1|vibrate|50|3|caixianlin
        (the counter makes every press a new state, even repeats). With two
        transmitters in range, both report the same press; the duplicate is
        harmless (the waiters take the first, discovery collapses by ID).
        """
        new_state = event.data["new_state"]
        if new_state is None or new_state.state in ("", "unknown", "unavailable"):
            return
        parts = new_state.state.split("|")
        if len(parts) < 2:
            return
        remote_id = parts[0].strip().upper()
        try:
            channel = int(parts[1])
        except ValueError:
            return
        model = model_for_protocol(parts[5].strip() if len(parts) > 5 else "")
        if model is None:
            _LOGGER.debug("Ignoring a remote of an unknown kind: %s", new_state.state)
            return
        if len(remote_id) != model.id_digits or any(c not in "0123456789ABCDEF" for c in remote_id):
            return
        # Real remotes use channels 1-8. Older firmware (before 3.0) passed on
        # radio noise that happened to have a valid CRC, e.g. "channel 81";
        # never offer that as a collar.
        if not 1 <= channel <= 8:
            _LOGGER.debug("Ignoring heard packet with impossible channel %s", channel)
            return

        # An "Auto-add from remote" dialog is listening: give it this press
        # (known collar or not; the dialog says so) and skip the Discovered offer.
        if self._remote_waiters:
            for fut in self._remote_waiters:
                if not fut.done():
                    fut.set_result((model.key, remote_id, channel))
            return

        # Already a collar? Then nothing to offer.
        for collar in self.collars.values():
            if (collar.remote.model.key, collar.remote_id, collar.channel) == (
                model.key, remote_id, channel
            ):
                return

        # Start (or re-surface) a discovery flow. HA collapses duplicates by the
        # flow's unique ID, and if the user pressed "Ignore" once, it stays
        # ignored.
        _LOGGER.debug("Offering newly heard collar %s ch%s (heard by %s)", remote_id, channel, tx.name)
        self.hass.async_create_task(
            self.hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={
                    CONF_MODEL: model.key,
                    CONF_REMOTE_ID: remote_id,
                    CONF_CHANNEL: channel,
                    "transmitter_entry_id": self.entry.entry_id,
                    "heard_by": tx.name,
                },
            )
        )
