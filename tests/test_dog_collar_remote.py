"""End-to-end tests of the Dog Collar Remote integration against a real (test) HA core."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dog_collar_remote.const import DOMAIN
from custom_components.dog_collar_remote.models import MODELS, RemoteModel

COLLAR_DATA = {
    "remote_id": "1A2B3C4D",
    "channel": 1,
    "shock_enabled": False,
    "max_shock": 30,
    "max_hold": 8.0,
}


def _tx_sub(es_entry) -> dict:
    """Sub-entry data for a transmitter on this ESPHome entry."""
    return {
        "data": {
            "esphome_entry_id": es_entry.entry_id,
            "esphome_node": es_entry.data["device_name"].replace("-", "_"),
        },
        "subentry_type": "transmitter",
        "title": es_entry.title,
        "unique_id": es_entry.entry_id,
    }


def _remote_sub(remote_id: str) -> dict:
    """Sub-entry data for a virtual transmitter (test key: "key-<remote ID>")."""
    return {
        "data": {"key": f"key-{remote_id}", "model": "dt612", "remote_id": remote_id},
        "subentry_type": "remote",
        "title": f"Remote {remote_id}",
        "unique_id": f"dt612_{remote_id}",
    }


def _collar_sub(name: str, data: dict) -> dict:
    """Sub-entry data for a collar; `data` has its remote's ID for convenience."""
    data = dict(data)
    key = f"key-{data.pop('remote_id')}"
    return {
        "data": {"remote": key, **data},
        "subentry_type": "collar",
        "title": name,
        "unique_id": f"{key}_{data['channel']}",
    }


async def _setup_transmitter(hass: HomeAssistant, esphome_entry, collars: dict[str, dict], more_tx=()):
    """The integration's entry with these transmitter(s) and collars, set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dog Collar Remote",
        unique_id=DOMAIN,
        data={},
        subentries_data=[_tx_sub(esphome_entry), *(_tx_sub(e) for e in more_tx)]
        + [_remote_sub(rid) for rid in dict.fromkeys(d["remote_id"] for d in collars.values())]
        + [_collar_sub(name, data) for name, data in collars.items()],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _devices(hass: HomeAssistant) -> list[dr.DeviceEntry]:
    """Every device of this integration."""
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    return dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)


def _collar_device(hass: HomeAssistant, name: str) -> dr.DeviceEntry:
    return next(d for d in _devices(hass) if d.name == name)


def _tx_device(hass: HomeAssistant, entry, name: str) -> dr.DeviceEntry:
    sid = next(s.subentry_id for s in entry.subentries.values() if s.subentry_type == "transmitter" and s.title == name)
    return next(d for d in _devices(hass) if (DOMAIN, sid) in d.identifiers)


async def test_user_flow_creates_entry_with_transmitter(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"esphome_entry_id": esphome_entry.entry_id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dog Collar Remote"
    assert result["data"] == {}
    await hass.async_block_till_done()
    entry = result["result"]
    (tx,) = [s for s in entry.subentries.values() if s.subentry_type == "transmitter"]
    assert tx.title == "Collar Transmitter"
    assert dict(tx.data) == {"esphome_entry_id": esphome_entry.entry_id, "esphome_node": "collar_transmitter"}
    # Its Status sensor: what the card builds the transmitter dropdown from.
    st = hass.states.get("sensor.collar_transmitter_status")
    assert st.attributes["collar_transmitter"] is True
    assert st.attributes["device_id"] == _tx_device(hass, entry, "Collar Transmitter").id

    # A second "Add integration" says to use Add transmitter instead.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "single_instance_allowed"


async def test_add_second_transmitter(hass: HomeAssistant, esphome_entry, esphome_entry2, fw_calls, fw_calls2) -> None:
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "transmitter"), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    # Only the ESPHome device that isn't a transmitter yet is offered.
    options = result["data_schema"].schema["esphome_entry_id"].config["options"]
    assert [o["value"] for o in options] == [esphome_entry2.entry_id]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"esphome_entry_id": esphome_entry2.entry_id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.collar_kitchen_status") is not None
    # No third device left to add.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "transmitter"), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_esphome_devices"


async def test_any_transmitter_any_collar(hass: HomeAssistant, esphome_entry, esphome_entry2, fw_calls, fw_calls2) -> None:
    """Press through the chosen transmitter; release follows it; stop quiets all."""
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA}, more_tx=[esphome_entry2])
    rex = _collar_device(hass, "Rex")
    kitchen = _tx_device(hass, entry, "Collar Kitchen")
    first = _tx_device(hass, entry, "Collar Transmitter")

    # No transmitter given: the first by name ("Collar Kitchen" < "Collar Transmitter").
    await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "beep"}, blocking=True)
    assert fw_calls2[-1][0] == "send" and not fw_calls

    # Through a chosen transmitter, held.
    await hass.services.async_call(
        DOMAIN, "press", {"collar": rex.id, "mode": "vibrate", "hold": True, "transmitter": first.id}, blocking=True
    )
    assert fw_calls[-1][0] == "send" and fw_calls[-1][1]["hold_seconds"] == 8.0
    # Switching transmitter released the old one first.
    assert fw_calls2[-1][0] == "release"
    assert hass.states.get("sensor.rex_last_command").attributes["last_transmitter"] == "Collar Transmitter"

    # Release without a transmitter goes to the one that is repeating.
    n1, n2 = len(fw_calls), len(fw_calls2)
    await hass.services.async_call(DOMAIN, "release", {"collar": rex.id}, blocking=True)
    assert fw_calls[n1:] == [("release", {})] and len(fw_calls2) == n2

    # Stop through Kitchen: Beep-1 stop there, release on the other.
    await hass.services.async_call(DOMAIN, "stop", {"collar": rex.id, "transmitter": kitchen.id}, blocking=True)
    assert fw_calls2[-1] == ("stop", {"remote_id": "1A2B3C4D", "channel": 1})
    assert fw_calls[-1] == ("release", {})

    # A collar's device ID is not a transmitter.
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "press", {"collar": rex.id, "mode": "beep", "transmitter": rex.id}, blocking=True
        )


async def test_heard_by_either_transmitter(hass: HomeAssistant, esphome_entry, esphome_entry2, fw_calls, fw_calls2) -> None:
    """Discovery works from every transmitter; the same press twice is offered once."""
    await _setup_transmitter(hass, esphome_entry, {}, more_tx=[esphome_entry2])
    hass.states.async_set("sensor.collar_kitchen_heard_packet", "4C12A0E7|2|beep|1|1")
    hass.states.async_set("sensor.collar_transmitter_heard_packet", "4C12A0E7|2|beep|1|1")
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1


@pytest.mark.parametrize("old_version", [1, 2])
async def test_move_over_from_jugbow(hass: HomeAssistant, esphome_entry, fw_calls, old_version) -> None:
    """Adding 3.0 offers to take over an old `jugbow` setup, limits and all.

    version 1 = 2.0-2.2 (the entry is the transmitter), 2 = 2.3 (sub-entries).
    """
    data = {**COLLAR_DATA, "shock_enabled": True, "max_shock": 42}
    collar = {"data": data, "subentry_type": "collar", "title": "Rex", "unique_id": "1A2B3C4D_1"}
    tx = _tx_sub(esphome_entry)
    old = MockConfigEntry(
        domain="jugbow",
        title=esphome_entry.title,
        version=old_version,
        data=tx["data"] if old_version == 1 else {},
        subentries_data=[collar] if old_version == 1 else [tx, collar],
    )
    old.add_to_hass(hass)
    # An entity of the old integration that holds the entity ID.
    er.async_get(hass).async_get_or_create(
        "number", "jugbow", "old_beep_level", config_entry=old, suggested_object_id="rex_beep_level"
    )

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "move_over"
    assert result["description_placeholders"] == {
        "transmitters": esphome_entry.title, "remotes": "DT-61(2/3)", "collars": "Rex"
    }
    assert hass.config_entries.async_entries("jugbow")            # nothing happens before "Submit"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries("jugbow")
    subs = {s.title: s for s in result["result"].subentries.values()}
    remote = subs["DT-61(2/3)"]                                # the old remote ID, now here
    assert remote.subentry_type == "remote" and remote.data["remote_id"] == "1A2B3C4D"
    limits = {k: v for k, v in data.items() if k != "remote_id"}
    assert dict(subs["Rex"].data) == {"remote": remote.data["key"], **limits}
    assert dict(subs[esphome_entry.title].data) == tx["data"]
    assert hass.states.get("number.rex_beep_level") is not None   # same entity ID as before
    rex = _collar_device(hass, "Rex")
    await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "shock", "level": 99}, blocking=True)
    assert fw_calls[-1][1]["level"] == 42                         # and still enforced
    assert fw_calls[-1][1]["remote_id"] == "1A2B3C4D"


async def _sub_flow(hass: HomeAssistant, entry, kind: str):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, kind), context={"source": SOURCE_USER}
    )


async def test_add_remote_then_collar_by_hand(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    entry = await _setup_transmitter(hass, esphome_entry, {})
    configure = hass.config_entries.subentries.async_configure
    # A collar needs a virtual transmitter first.
    result = await _sub_flow(hass, entry, "collar")
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_remotes"

    result = await _sub_flow(hass, entry, "remote")
    result = await configure(result["flow_id"], {"model": "dt612", "remote_id": "1A2B3C4"})
    assert result["errors"] == {"remote_id": "invalid_remote_id"}
    result = await configure(result["flow_id"], {"model": "dt612", "remote_id": "1a 2b 3c 4d"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    (remote,) = [s for s in entry.subentries.values() if s.subentry_type == "remote"]
    assert remote.title == "DT-61(2/3)" and remote.data["remote_id"] == "1A2B3C4D"
    # The same remote again is refused.
    result = await _sub_flow(hass, entry, "remote")
    result = await configure(result["flow_id"], {"model": "dt612", "remote_id": "1A2B3C4D"})
    assert result["errors"] == {"base": "remote_in_use"}

    collar = {"name": "Rex", "remote": remote.data["key"], "channel": 1,
              "shock_enabled": False, "max_shock": 30, "max_hold": 8}
    result = await _sub_flow(hass, entry, "collar")
    result = await configure(result["flow_id"], collar)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("number.rex_beep_level") is not None
    # Its channel is taken now.
    result = await _sub_flow(hass, entry, "collar")
    result = await configure(result["flow_id"], {**collar, "name": "Bella"})
    assert result["errors"] == {"base": "collar_in_use"}


async def test_three_device_types(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """Collars are children of their virtual transmitter, not of the ESP32."""
    entry = await _setup_transmitter(
        hass, esphome_entry, {"Rex": COLLAR_DATA, "Bella": {**COLLAR_DATA, "channel": 2}}
    )
    remote = _collar_device(hass, "Remote 1A2B3C4D")
    assert (remote.manufacturer, remote.model, remote.serial_number) == (
        "Jugbow / HapTop", "DT-61(2/3)", "1A2B3C4D"
    )
    assert remote.via_device_id is None
    for name in ("Rex", "Bella"):
        assert _collar_device(hass, name).via_device_id == remote.id
    assert _tx_device(hass, entry, "Collar Transmitter").via_device_id is None


async def test_edit_remote_id_keeps_collars(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    sid = next(s.subentry_id for s in entry.subentries.values() if s.subentry_type == "remote")
    result = await entry.start_subentry_reconfigure_flow(hass, sid)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"model": "dt612", "remote_id": "4C12A0E7", "name": "Blue remote"}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    rex = _collar_device(hass, "Rex")
    assert _collar_device(hass, "Blue remote").id == rex.via_device_id
    await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "beep"}, blocking=True)
    assert fw_calls[-1][1]["remote_id"] == "4C12A0E7"


async def test_deleted_remote_keeps_collar_settings(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """The collar is out of use with a Repairs notice, until it gets another remote."""
    entry = await _setup_transmitter(
        hass, esphome_entry, {"Rex": COLLAR_DATA, "Bella": {**COLLAR_DATA, "remote_id": "4C12A0E7"}}
    )
    by_title = {s.title: s for s in entry.subentries.values()}
    rex = by_title["Rex"].subentry_id
    hass.config_entries.async_remove_subentry(entry, by_title["Remote 1A2B3C4D"].subentry_id)
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"orphan_collar_{rex}") is not None
    assert rex in entry.subentries and rex not in entry.runtime_data.collars

    result = await entry.start_subentry_reconfigure_flow(hass, rex)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Rex", "remote": "key-4C12A0E7", "channel": 2,
         "shock_enabled": False, "max_shock": 30, "max_hold": 8},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, f"orphan_collar_{rex}") is None
    assert rex in entry.runtime_data.collars


async def test_esphome_device_renamed(hass: HomeAssistant, esphome_entry, fw_calls, fw_calls2) -> None:
    """Renaming the ESPHome device changes its action names; we follow."""
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    hass.config_entries.async_update_entry(
        esphome_entry, data={**esphome_entry.data, "device_name": "collar-kitchen"}
    )
    rex = _collar_device(hass, "Rex")
    await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "beep"}, blocking=True)
    assert fw_calls2 and not fw_calls
    # And its name here can be changed.
    sid = next(s.subentry_id for s in entry.subentries.values() if s.subentry_type == "transmitter")
    result = await entry.start_subentry_reconfigure_flow(hass, sid)
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {"name": "Kitchen"})
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.subentries[sid].title == "Kitchen"
    assert _tx_device(hass, entry, "Kitchen").name == "Kitchen"


async def test_model_without_shock(hass: HomeAssistant, esphome_entry, fw_calls, monkeypatch) -> None:
    """A collar only gets what its model can do."""
    beeper = RemoteModel("dt612", "Beeper", ("Test",), 2, {"beep": 4, "vibrate": 10})
    monkeypatch.setitem(MODELS, "dt612", beeper)
    await _setup_transmitter(hass, esphome_entry, {"Rex": {**COLLAR_DATA, "shock_enabled": True}})
    assert hass.states.get("number.rex_beep_level").attributes["max"] == 4
    assert hass.states.get("number.rex_shock_level") is None
    assert hass.states.get("button.rex_shock") is None
    attrs = hass.states.get("sensor.rex_last_command").attributes
    assert attrs["modes"] == ["beep", "vibrate"] and attrs["shock_enabled"] is False
    rex = _collar_device(hass, "Rex")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "shock"}, blocking=True)
    assert not fw_calls


SLOPE = {"remote_id": "1A2B", "channel": 2, "shock_enabled": True, "max_shock": 25, "max_hold": 5.0}


async def _setup_slopehill(hass: HomeAssistant, esphome_entry):
    """A SLOPEHILL 880 collar (other protocol, 4-digit ID, light)."""
    remote = _remote_sub("1A2B")
    remote["data"]["model"] = "caixianlin880"
    entry = MockConfigEntry(
        domain=DOMAIN, title="Dog Collar Remote", unique_id=DOMAIN, data={},
        subentries_data=[_tx_sub(esphome_entry), remote, _collar_sub("Rex", SLOPE)],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_slopehill_commands(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """Goes out through `transmit`, with its own levels, and with this collar's limits."""
    await _setup_slopehill(hass, esphome_entry)
    rex = _collar_device(hass, "Rex")
    attrs = hass.states.get("sensor.rex_last_command").attributes
    assert attrs["modes"] == ["beep", "vibrate", "light", "shock"]
    assert attrs["level_max"] == {"vibrate": 99, "shock": 25}        # beep and light have no level
    assert hass.states.get("number.rex_beep_level") is None
    press = lambda **kw: hass.services.async_call(DOMAIN, "press", {"collar": rex.id, **kw}, blocking=True)
    base = {"protocol": "caixianlin", "remote_id": "1A2B", "channel": 2}
    await press(mode="beep")
    assert fw_calls[-1] == ("transmit", {**base, "mode": "beep", "level": 0, "hold_seconds": 0.0})
    await press(mode="shock", level=99, hold=True)
    assert fw_calls[-1] == ("transmit", {**base, "mode": "shock", "level": 25, "hold_seconds": 5.0})
    await press(mode="light")
    assert fw_calls[-1][1]["mode"] == "light"
    assert hass.states.get("sensor.rex_last_command").state == "Light"
    await hass.services.async_call(DOMAIN, "stop", {"collar": rex.id}, blocking=True)
    assert fw_calls[-1] == ("transmit", {**base, "mode": "stop", "level": 0, "hold_seconds": 0.0})
    assert not [c for c in fw_calls if c[0] in ("send", "stop")]


async def test_blackdog(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """Heard, added, and sent to in its own protocol; beep has levels, light doesn't."""
    await _setup_transmitter(hass, esphome_entry, {})
    hass.states.async_set("sensor.collar_transmitter_heard_packet", "1A2B3C4D5E|2|shock|7|1|smartpet")
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["title_placeholders"]["name"] == "BLACKDOG OT9 · channel 2"
    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Rex", "shock_enabled": True, "max_shock": 20, "max_hold": 5}
    )
    await hass.async_block_till_done()
    attrs = hass.states.get("sensor.rex_last_command").attributes
    assert attrs["modes"] == ["beep", "vibrate", "light", "shock"]
    assert attrs["level_max"] == {"beep": 8, "vibrate": 16, "shock": 20}
    assert hass.states.get("button.rex_pair_collar") is None
    rex = _collar_device(hass, "Rex")
    await hass.services.async_call(DOMAIN, "press", {"collar": rex.id, "mode": "shock", "level": 99}, blocking=True)
    assert fw_calls[-1] == ("transmit", {"protocol": "smartpet", "remote_id": "1A2B3C4D5E", "channel": 2,
                                         "mode": "shock", "level": 20, "hold_seconds": 0.0})


async def test_pair_button(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """Pairing only ever beeps, whatever the dials say."""
    await _setup_slopehill(hass, esphome_entry)
    await hass.services.async_call("button", "press", {"entity_id": "button.rex_pair_collar"}, blocking=True)
    assert fw_calls == [("transmit", {"protocol": "caixianlin", "remote_id": "1A2B", "channel": 2,
                                      "mode": "beep", "level": 0, "hold_seconds": 4.0})]


async def test_no_pair_button_for_dt61(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    assert hass.states.get("button.rex_pair_collar") is None
    assert hass.states.get("button.rex_light") is None


async def test_old_firmware_says_so(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    hass.services.async_remove("esphome", "collar_transmitter_transmit")
    await _setup_slopehill(hass, esphome_entry)
    with pytest.raises(HomeAssistantError, match="newer firmware"):
        await hass.services.async_call(
            DOMAIN, "press", {"collar": _collar_device(hass, "Rex").id, "mode": "beep"}, blocking=True
        )


async def test_new_remote_without_id(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """Empty ID: a new one is made up, where the collars can be paired to it."""
    entry = await _setup_transmitter(hass, esphome_entry, {})
    configure = hass.config_entries.subentries.async_configure
    result = await _sub_flow(hass, entry, "remote")
    result = await configure(result["flow_id"], {"model": "dt612"})
    assert result["errors"] == {"remote_id": "invalid_remote_id"}
    result = await configure(result["flow_id"], {"model": "caixianlin880", "remote_id": "1A2B3C4D"})
    assert result["errors"] == {"remote_id": "invalid_remote_id"}
    result = await configure(result["flow_id"], {"model": "caixianlin880"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "SLOPEHILL 880"
    await hass.async_block_till_done()
    (remote,) = [s for s in entry.subentries.values() if s.subentry_type == "remote"]
    assert len(remote.data["remote_id"]) == 4 and int(remote.data["remote_id"], 16) > 0


async def test_press_any_remote_to_identify(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """The system tells from the signal which kind of remote was pressed."""
    entry = await _setup_transmitter(hass, esphome_entry, {})
    heard = "sensor.collar_transmitter_heard_packet"
    hass.states.async_set(heard, "1A2B|3|light|7|1|somethingelse")          # unknown kind
    hass.states.async_set(heard, "1A2B3C4D|1|beep|0|2|caixianlin")          # wrong length
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    hass.states.async_set(heard, "1A2B|3|vibrate|50|3|caixianlin")
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["title_placeholders"]["name"] == "SLOPEHILL 880 · channel 3"
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Bella", "shock_enabled": False, "max_shock": 20, "max_hold": 5}
    )
    assert result["reason"] == "collar_added"
    await hass.async_block_till_done()
    remote = next(s for s in entry.subentries.values() if s.subentry_type == "remote")
    assert remote.data["model"] == "caixianlin880" and remote.data["remote_id"] == "1A2B"
    assert hass.states.get("button.bella_light") is not None
    # Known now: pressing it again offers nothing.
    hass.states.async_set(heard, "1A2B|3|beep|0|4|caixianlin")
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_press_limits_and_hold(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    dev = _collar_device(hass, "Rex")
    assert dev.model == "DT-61(2/3) · channel 1"

    # Dial says beep 3 -> press sends beep 3, no hold.
    await hass.services.async_call("number", "set_value", {"entity_id": "number.rex_beep_level", "value": 3}, blocking=True)
    await hass.services.async_call(DOMAIN, "press", {"collar": dev.id, "mode": "beep"}, blocking=True)
    assert fw_calls[-1] == ("send", {"remote_id": "1A2B3C4D", "channel": 1, "mode": "beep", "level": 3, "hold_seconds": 0.0})

    # Held vibrate asking for 40 -> clamped to 16, repeats up to max_hold (8 s).
    await hass.services.async_call(DOMAIN, "press", {"collar": dev.id, "mode": "vibrate", "level": 40, "hold": True}, blocking=True)
    assert fw_calls[-1][1]["level"] == 16 and fw_calls[-1][1]["hold_seconds"] == 8.0

    # Shock is off for this collar -> refused, nothing sent.
    n = len(fw_calls)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "press", {"collar": dev.id, "mode": "shock"}, blocking=True)
    assert len(fw_calls) == n

    # Release and Stop reach the firmware.
    await hass.services.async_call(DOMAIN, "release", {"collar": dev.id}, blocking=True)
    await hass.services.async_call(DOMAIN, "stop", {"collar": dev.id}, blocking=True)
    assert fw_calls[-2][0] == "release"
    assert fw_calls[-1] == ("stop", {"remote_id": "1A2B3C4D", "channel": 1})

    # The card's data sensor.
    st = hass.states.get("sensor.rex_last_command")
    assert st.state == "Stop"
    assert st.attributes["dog_collar"] is True
    assert st.attributes["device_id"] == dev.id
    assert st.attributes["level_entities"]["beep"] == "number.rex_beep_level"
    assert st.attributes["levels"]["beep"] == 3


async def test_shock_cap(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    await _setup_transmitter(hass, esphome_entry, {"Rex": {**COLLAR_DATA, "shock_enabled": True, "max_shock": 25}})
    dev = _collar_device(hass, "Rex")
    # The shock dial tops out at the collar's cap.
    assert hass.states.get("number.rex_shock_level").attributes["max"] == 25
    await hass.services.async_call(DOMAIN, "press", {"collar": dev.id, "mode": "shock", "level": 99}, blocking=True)
    assert fw_calls[-1][1]["level"] == 25
    # The plain button sends once at the dial's level.
    await hass.services.async_call("button", "press", {"entity_id": "button.rex_shock"}, blocking=True)
    assert fw_calls[-1][1]["mode"] == "shock" and fw_calls[-1][1]["hold_seconds"] == 0.0


async def test_discovery_adds_collar(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    heard = "sensor.collar_transmitter_heard_packet"

    # A known collar: nothing offered.
    hass.states.async_set(heard, "1A2B3C4D|1|beep|1|5")
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # A new remote (pressed twice): offered once.
    hass.states.async_set(heard, "4C12A0E7|2|vibrate|3|9")
    hass.states.async_set(heard, "4C12A0E7|2|vibrate|3|10")
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["title_placeholders"]["name"] == "DT-61(2/3) · channel 2"

    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {"name": "Bella", "shock_enabled": False, "max_shock": 20, "max_hold": 5}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "collar_added"
    await hass.async_block_till_done()
    titles = sorted(s.title for s in entry.subentries.values() if s.subentry_type == "collar")
    assert titles == ["Bella", "Rex"]
    assert hass.states.get("number.bella_vibrate_level") is not None


async def test_reconfigure_collar(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    sid = next(s.subentry_id for s in entry.subentries.values() if s.subentry_type == "collar")
    result = await entry.start_subentry_reconfigure_flow(hass, sid)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Rex", "remote": "key-1A2B3C4D", "channel": 1, "shock_enabled": True, "max_shock": 45, "max_hold": 3},
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.subentries[sid].data["max_shock"] == 45
    assert hass.states.get("number.rex_shock_level").attributes["max"] == 45


async def test_learn_from_remote(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """'Auto-add from remote' waits for a press, then adds a collar sub-entry."""
    entry = await _setup_transmitter(hass, esphome_entry, {"Rex": COLLAR_DATA})
    heard = "sensor.collar_transmitter_heard_packet"

    # Open the dialog: it shows the "listening" spinner.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "learn"), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["progress_action"] == "listen"

    # A remote that is ALREADY a collar: the dialog says so, nothing added,
    # and no Discovered card appears either.
    hass.states.async_set(heard, "1A2B3C4D|1|beep|1|5")
    await hass.async_block_till_done()
    # (HA moves the flow on by itself once the listen task finishes.)
    result = await hass.config_entries.subentries.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_learned"

    # Again, with a new remote: name + limits form, then a collar sub-entry.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "learn"), context={"source": SOURCE_USER}
    )
    hass.states.async_set(heard, "4C12A0E7|2|vibrate|3|9")
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "found"
    assert result["description_placeholders"] == {
        "model": "Jugbow / HapTop DT-61(2/3)", "remote_id": "4C12A0E7", "channel": "2"
    }
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Bella", "shock_enabled": False, "max_shock": 20, "max_hold": 5},
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "collar_added"
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(entry.entry_id)
    bella = next(s for s in entry.subentries.values() if s.title == "Bella")
    assert bella.subentry_type == "collar"
    # That remote was new, so it was added too.
    remote = next(s for s in entry.subentries.values() if s.data.get("remote_id") == "4C12A0E7")
    assert remote.title == "DT-61(2/3)"
    assert dict(bella.data) == {
        "remote": remote.data["key"], "channel": 2, "shock_enabled": False, "max_shock": 20, "max_hold": 5.0,
    }
    # The press went to the dialog, not to a Discovered card.
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert hass.states.get("number.bella_beep_level") is not None


async def test_learn_times_out(hass: HomeAssistant, esphome_entry, fw_calls, monkeypatch) -> None:
    """Nothing pressed: 'Nothing heard', and Submit listens again."""
    monkeypatch.setattr("custom_components.dog_collar_remote.config_flow.LEARN_TIMEOUT", 0.05)
    entry = await _setup_transmitter(hass, esphome_entry, {})
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "learn"), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "nothing_heard"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS


async def test_noise_channel_not_offered(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """A heard 'packet' with an impossible channel (radio noise) is ignored."""
    await _setup_transmitter(hass, esphome_entry, {})
    hass.states.async_set("sensor.collar_transmitter_heard_packet", "FAD218CF|81|beep|1|3")
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_transmitter_model_shows_radio_chip(hass: HomeAssistant, esphome_entry, fw_calls) -> None:
    """The firmware's "Radio" sensor becomes the transmitter device's model."""
    entry = await _setup_transmitter(hass, esphome_entry, {})
    device = _tx_device(hass, entry, "Collar Transmitter")
    assert device.model == "ESP32 transmitter"                 # firmware not connected yet
    assert hass.states.get("sensor.collar_transmitter_status").state == "offline"
    hass.states.async_set("sensor.collar_transmitter_radio", "SX127x")
    await hass.async_block_till_done()
    device = _tx_device(hass, entry, "Collar Transmitter")
    assert device.model == "ESP32 + SX127x transmitter"
    st = hass.states.get("sensor.collar_transmitter_status")
    assert st.state == "online" and st.attributes["radio"] == "SX127x"
