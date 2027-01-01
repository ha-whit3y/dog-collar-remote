"""Edge cases found in a bug hunt: migration, crashes, and everything that could let a hold run on."""

import asyncio, pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, area_registry as ar
from homeassistant.config_entries import ConfigEntryState, ConfigEntryDisabler
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache_with_extra_data
from custom_components.dog_collar_remote import async_remove_config_entry_device
from custom_components.dog_collar_remote.const import DOMAIN
from .test_dog_collar_remote import _setup, _device, _call, _group, _tx_data, COLLAR_DATA, SLOPE, _menu

SH = {**COLLAR_DATA, "shock_enabled": True}
L = {"shock_enabled": True, "max_shock": 42, "max_hold": 4.0}


def v1(hass, es, *, disabled_by=None, stale=False):
    def sub(k, t, d):
        return {"subentry_type": k, "title": t, "unique_id": t, "data": d}

    subs = [
        sub("transmitter", "TxA", {k: v for k, v in _tx_data(es).items() if k != "name"}),
        sub("remote", "R1", {"key": "k1", "model": "dt612", "remote_id": "1A2B3C4D"}),
        sub("remote", "R2", {"key": "k2", "model": "caixianlin880", "remote_id": "1A2B"}),
        sub("remote", "R3", {"key": "k3", "model": "dt612", "remote_id": "4C12A0E7"}),
    ]
    for i in range(6):
        subs.append(sub("collar", f"C{i}", {"remote": f"k{i // 2 + 1}", "channel": i % 2 + 1, **L}))
    e = MockConfigEntry(
        domain=DOMAIN,
        title="Dog",
        unique_id=DOMAIN,
        version=1,
        data={},
        subentries_data=subs,
        disabled_by=disabled_by,
    )
    e.add_to_hass(hass)
    d, r = dr.async_get(hass), er.async_get(hass)
    sid = {s.title: s.subentry_id for s in e.subentries.values()}
    dev = {}
    ent = {}
    area = ar.async_get(hass).async_get_or_create("Yard").id
    for n, s in sid.items():
        x = d.async_get_or_create(
            config_entry_id=e.entry_id,
            config_subentry_id=s,
            identifiers={(DOMAIN, s)},
            name=n,
            model="x",
            manufacturer="m",
            sw_version="3",
        )
        kw = {"area_id": area}
        if n[0] == "C":
            kw["via_device_id"] = dev[f"R{int(n[1]) // 2 + 1}"]
        if n in ("C1", "R1"):
            kw["name_by_user"] = n + "x"
        if n == "C5":
            kw["disabled_by"] = dr.DeviceEntryDisabler.USER
        d.async_update_device(x.id, **kw)
        dev[n] = x.id
        if n[0] == "C":
            for p, role in (
                ("number", "vibrate_level"),
                ("number", "shock_level"),
                ("button", "shock"),
                ("button", "stop"),
                ("sensor", "info"),
            ):
                y = r.async_get_or_create(
                    p,
                    DOMAIN,
                    f"{s}_{role}",
                    config_entry=e,
                    config_subentry_id=s,
                    device_id=x.id,
                    suggested_object_id=f"{n}_{role}",
                    has_entity_name=True,
                )
                ent[n, role] = (y.entity_id, y.id)
                if n == "C2" and role == "shock":
                    r.async_update_entity(y.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
                if n == "C3" and role == "info":
                    r.async_update_entity(y.entity_id, name="Zap", area_id=area)
    d._live_device_ids.clear()
    return e, sid, dev, ent, area


def check(hass, dev, ent, area):
    d, r = dr.async_get(hass), er.async_get(hass)
    for n, i in dev.items():
        x = d.async_get(i)
        assert x is not None, n
        assert x.area_id == area, n
        assert x.config_subentry_id is None
    assert d.async_get(dev["C1"]).name_by_user == "C1x"
    assert d.async_get(dev["C5"]).disabled_by
    for k, (eid, i) in ent.items():
        y = r.async_get(eid)
        assert y and y.id == i, k
    assert r.async_get(ent["C2", "shock"][0]).disabled_by
    assert r.async_get(ent["C3", "info"][0]).name == "Zap"


async def test_migrate_realistic(hass, esphome_entry, fw_calls):
    e, sid, dev, ent, area = v1(hass, esphome_entry)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ent["C0", "vibrate_level"][0], "7"),
                {
                    "native_max_value": 16,
                    "native_min_value": 1,
                    "native_step": 1,
                    "native_unit_of_measurement": None,
                    "native_value": 7,
                },
            ),
            (
                State(ent["C0", "shock_level"][0], "60"),
                {
                    "native_max_value": 99,
                    "native_min_value": 1,
                    "native_step": 1,
                    "native_unit_of_measurement": None,
                    "native_value": 60,
                },
            ),
        ],
    )
    assert await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    check(hass, dev, ent, area)
    a = hass.states.get(ent["C0", "info"][0]).attributes
    assert a["levels"]["vibrate"] == 7 and a["levels"]["shock"] == 42
    p = _group(hass, "physical")
    for _ in range(2):
        for x in (p, e):
            assert await hass.config_entries.async_reload(x.entry_id)
        await hass.async_block_till_done()
    check(hass, dev, ent, area)
    assert hass.states.get(ent["C0", "info"][0]).attributes["levels"]["vibrate"] == 7


async def test_entry_disabled_then_enabled(hass, esphome_entry, fw_calls):
    e, sid, dev, ent, area = v1(hass, esphome_entry, disabled_by=ConfigEntryDisabler.USER)
    from homeassistant.config_entries import SOURCE_USER
    from homeassistant.setup import async_setup_component

    await async_setup_component(hass, DOMAIN, {})
    res = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    if res["type"] == "form":
        await hass.config_entries.flow.async_configure(
            res["flow_id"], {"esphome_entry_id": esphome_entry.entry_id}
        )
        await hass.async_block_till_done()
    await hass.config_entries.async_set_disabled_by(e.entry_id, None)
    await hass.async_block_till_done()
    check(hass, dev, ent, area)
    assert len(_group(hass, "physical").data["transmitters"]) == 1


async def test_import_lost_when_physical_already_sets_up(
    hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2
):
    """virtual has pending; physical exists w/ another tx (restart before the import ran)"""
    virtual = await _setup(hass, [esphome_entry2], {"Rex": COLLAR_DATA})
    hass.config_entries.async_update_entry(
        virtual, data={**virtual.data, "pending_transmitters": {"txp": _tx_data(esphome_entry)}}
    )
    p = _group(hass, "physical")
    await hass.config_entries.async_reload(p.entry_id)
    await hass.config_entries.async_reload(virtual.entry_id)
    await hass.async_block_till_done()
    assert "txp" in p.data["transmitters"]


@pytest.mark.parametrize("which", ["both", "devices", "entities"])
async def test_crash_registry_not_saved(hass, esphome_entry, fw_calls, which):
    """Entries store saved (1 s) as v2, registries (10 s) not."""
    e, sid, dev, ent, area = v1(hass, esphome_entry)
    d, r = dr.async_get(hass), er.async_get(hass)
    from types import MappingProxyType

    tx = {sid["TxA"]: _tx_data(esphome_entry)}
    keys = {"k1": sid["R1"], "k2": sid["R2"], "k3": sid["R3"]}
    remotes = {
        s.subentry_id: {"name": s.title, "model": s.data["model"], "remote_id": s.data["remote_id"]}
        for s in e.subentries.values()
        if s.subentry_type == "remote"
    }
    coll = {
        s.subentry_id: {"name": s.title, **s.data, "remote": keys[s.data["remote"]]}
        for s in e.subentries.values()
        if s.subentry_type == "collar"
    }
    hass.config_entries.async_update_entry(
        e,
        version=2,
        unique_id="virtual",
        data={"group": "virtual", "remotes": remotes, "collars": coll, "pending_transmitters": tx},
    )
    object.__setattr__(e, "subentries", MappingProxyType({}))
    if which == "devices":
        for x in er.async_entries_for_config_entry(r, e.entry_id):
            r.async_update_entity(x.entity_id, config_subentry_id=None)
    if which == "entities":
        for x in dr.async_entries_for_config_entry(d, e.entry_id):
            for y in er.async_entries_for_device(r, x.id, include_disabled_entities=True):
                pass
    ok = await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    assert ok, e.reason
    check(hass, dev, ent, area)


async def test_max_hold_lowered_during_hold(hass, esphome_entry, fw_calls):
    await _setup(hass, [esphome_entry], {"Rex": {**SH, "max_hold": 30.0}})
    await _call(hass, DOMAIN, "press", collar=_device(hass, "Rex").id, mode="shock", hold=True)
    assert fw_calls[-1][1]["hold_seconds"] == 30
    await _call(hass, "number", "set_value", entity_id="number.rex_longest_hold", value=1)
    assert fw_calls[-1][0] == "release"


async def test_failed_stop_shown(hass, esphome_entry, fw_calls):
    await _setup(hass, [esphome_entry], {"Rex": SH})

    async def h(c):
        hass.states.async_set("sensor.collar_transmitter_last_sent", "TX FAILED (x)")

    hass.services.async_register("esphome", "collar_transmitter_stop", h)
    await _call(hass, DOMAIN, "stop", collar=_device(hass, "Rex").id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rex_last_command").state.startswith("NOT SENT")


async def test_failed_two_collars_two_tx(hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2):
    await _setup(hass, [esphome_entry, esphome_entry2], {"Rex": SH, "Bella": {**SH, "channel": 2}})
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=_device(hass, "Rex").id,
        mode="beep",
        transmitter=_device(hass, "Collar Transmitter").id,
    )
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=_device(hass, "Bella").id,
        mode="beep",
        transmitter=_device(hass, "Collar Kitchen").id,
    )
    hass.states.async_set("sensor.collar_transmitter_last_sent", "TX FAILED (x)")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rex_last_command").state.startswith("NOT SENT")


async def test_pair_during_hold_other_tx(hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2):
    await _setup(hass, [esphome_entry, esphome_entry2], {"Rex": SLOPE}, model="caixianlin880")
    for t in ("collar_transmitter", "collar_kitchen"):
        hass.states.async_set(f"sensor.{t}_radio", "SX127x")
    rex = _device(hass, "Rex").id
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=rex,
        mode="shock",
        hold=True,
        transmitter=_device(hass, "Collar Transmitter").id,
    )
    await _call(hass, "button", "press", entity_id="button.rex_pair_collar")
    await _call(hass, DOMAIN, "release", collar=rex)
    await hass.async_block_till_done()
    assert fw_calls[-1][0] == "release"


async def test_button_hold_then_switch_off_after_other_tx(
    hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2
):
    """hold shock via A; tap via B fails (offline); release"""
    await _setup(hass, [esphome_entry, esphome_entry2], {"Rex": SH})
    rex = _device(hass, "Rex").id
    a = _device(hass, "Collar Transmitter").id
    b = _device(hass, "Collar Kitchen").id
    await _call(hass, DOMAIN, "press", collar=rex, mode="shock", hold=True, transmitter=a)
    n = len(fw_calls)
    hass.services.async_remove("esphome", "collar_kitchen_send")
    with pytest.raises(HomeAssistantError):
        await _call(hass, DOMAIN, "press", collar=rex, mode="beep", transmitter=b)
    await hass.async_block_till_done()
    assert ("release", {}) in fw_calls[n:]


async def test_failed_repress_keeps_hold_known(hass, esphome_entry, fw_calls):
    """hold shock; a second press errors on its way; turning shock off must still release"""
    await _setup(hass, [esphome_entry], {"Rex": SH})
    rex = _device(hass, "Rex").id
    await _call(hass, DOMAIN, "press", collar=rex, mode="shock", hold=True)

    async def bad(c):
        raise HomeAssistantError("timeout")

    hass.services.async_register("esphome", "collar_transmitter_send", bad)
    with pytest.raises(HomeAssistantError):
        await _call(hass, DOMAIN, "press", collar=rex, mode="beep")
    await _call(hass, "switch", "turn_off", entity_id="switch.rex_allow_shock")
    assert fw_calls[-1][0] == "release"


async def test_stop_falls_back_to_online(hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2):
    await _setup(hass, [esphome_entry, esphome_entry2], {"Rex": SH})
    rex = _device(hass, "Rex").id
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=rex,
        mode="shock",
        hold=True,
        transmitter=_device(hass, "Collar Transmitter").id,
    )
    for s in ("send", "release", "stop", "transmit"):
        hass.services.async_remove("esphome", f"collar_transmitter_{s}")
    hass.states.async_set("sensor.collar_transmitter_radio", "unavailable")
    hass.states.async_set("sensor.collar_transmitter_heard_packet", "unavailable")
    try:
        await _call(hass, DOMAIN, "stop", collar=rex)
    except HomeAssistantError:
        pass
    assert fw_calls2 and fw_calls2[-1][0] == "stop"


async def test_ha_stop_releases(hass, esphome_entry, fw_calls):
    await _setup(hass, [esphome_entry], {"Rex": {**SH, "max_hold": 30.0}})
    await _call(hass, DOMAIN, "press", collar=_device(hass, "Rex").id, mode="shock", hold=True)
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert fw_calls[-1][0] == "release"


async def test_delete_remote_while_unloaded(hass, esphome_entry, fw_calls):
    v = await _setup(hass, [esphome_entry], {"Rex": SH})
    r = _device(hass, "Remote 1A2B3C4D")
    await hass.config_entries.async_unload(v.entry_id)
    with pytest.raises(HomeAssistantError):
        await async_remove_config_entry_device(hass, v, r)


async def test_delete_remote_unknown_model(hass, esphome_entry, fw_calls, monkeypatch):
    from custom_components.dog_collar_remote.models import MODELS

    v = await _setup(hass, [esphome_entry], {"Rex": SH})
    r = _device(hass, "Remote 1A2B3C4D")
    monkeypatch.delitem(MODELS, "dt612")
    await hass.config_entries.async_reload(v.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError):
        await async_remove_config_entry_device(hass, v, r)


async def test_remove_group_readd(hass, esphome_entry, fw_calls):
    await _setup(hass, [esphome_entry], {"Rex": SH})
    for g in ("virtual", "physical"):
        await hass.config_entries.async_remove(_group(hass, g).entry_id)
        await hass.async_block_till_done()
        if g == "virtual":
            res = await _menu(hass, "remote")
            res = await hass.config_entries.flow.async_configure(
                res["flow_id"], {"model": "dt612", "remote_id": "1A2B3C4D"}
            )
            await hass.async_block_till_done()
            res = await _menu(hass, "collar")
            (rid,) = _group(hass, "virtual").data["remotes"]
            await hass.config_entries.flow.async_configure(
                res["flow_id"],
                {
                    "name": "Rex",
                    "remote": rid,
                    "channel": 1,
                    "shock_enabled": False,
                    "max_shock": 5,
                    "max_hold": 8,
                },
            )
            await hass.async_block_till_done()
            a = hass.states.get("sensor.rex_last_command").attributes
            assert a["max_shock"] == 5 and not a["shock_enabled"]
        else:
            res = await _menu(hass, "transmitter")
            await hass.config_entries.flow.async_configure(
                res["flow_id"], {"esphome_entry_id": esphome_entry.entry_id}
            )
            await hass.async_block_till_done()
            await _call(hass, DOMAIN, "press", collar=_device(hass, "Rex").id, mode="beep")


async def test_set_channel_race(hass, esphome_entry, fw_calls):
    v = await _setup(hass, [esphome_entry], {"Rex": SH, "Bella": {**SH, "channel": 2}})

    async def slow(c):
        await asyncio.sleep(0.05)
        fw_calls.append(("release", {}))

    for n in ("Rex", "Bella"):
        await _call(hass, DOMAIN, "press", collar=_device(hass, n).id, mode="beep", hold=True)
    hass.services.async_register("esphome", "collar_transmitter_release", slow)
    await asyncio.gather(
        *(
            _call(hass, "select", "select_option", entity_id=f"select.{n}_channel", option="3")
            for n in ("rex", "bella")
        ),
        return_exceptions=True,
    )
    assert len({c["channel"] for c in v.data["collars"].values()}) == 2


async def test_disabled_virtual_add(hass, esphome_entry, fw_calls):
    v = await _setup(hass, [esphome_entry], {"Rex": SH})
    await hass.config_entries.async_set_disabled_by(v.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    res = await _menu(hass, "remote")
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"], {"model": "dt612", "remote_id": "1A2B3C40"}
    )
    await hass.async_block_till_done()
    assert res.get("reason") != "added"


async def test_mid_hold_press_race(hass, esphome_entry, fw_calls):
    """slow firmware answer; max_shock lowered while press in flight"""
    await _setup(hass, [esphome_entry], {"Rex": SH})
    ev = asyncio.Event()

    async def slow(c):
        fw_calls.append(("send", dict(c.data)))
        await ev.wait()

    hass.services.async_register("esphome", "collar_transmitter_send", slow)
    t = hass.async_create_task(
        _call(hass, DOMAIN, "press", collar=_device(hass, "Rex").id, mode="shock", level=30, hold=True)
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0.01)
    await _call(hass, "number", "set_value", entity_id="number.rex_max_shock", value=1)
    assert fw_calls[-1][0] == "release"
    ev.set()
    await t


async def test_physical_setup_fails_once(hass, esphome_entry, fw_calls, monkeypatch):
    import custom_components.dog_collar_remote as m

    e, sid, dev, ent, area = v1(hass, esphome_entry)
    orig = m._make_transmitter_devices

    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(m, "_make_transmitter_devices", boom)
    await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    monkeypatch.setattr(m, "_make_transmitter_devices", orig)
    p = _group(hass, "physical")
    assert p.state is ConfigEntryState.SETUP_ERROR
    await hass.config_entries.async_reload(p.entry_id)
    await hass.async_block_till_done()
    check(hass, dev, ent, area)
    assert len(p.data["transmitters"]) == 1


async def test_unload_physical_two_holds(hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2):
    await _setup(hass, [esphome_entry, esphome_entry2], {"Rex": SH, "Bella": {**SH, "channel": 2}})
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=_device(hass, "Rex").id,
        mode="shock",
        hold=True,
        transmitter=_device(hass, "Collar Transmitter").id,
    )
    await _call(
        hass,
        DOMAIN,
        "press",
        collar=_device(hass, "Bella").id,
        mode="shock",
        hold=True,
        transmitter=_device(hass, "Collar Kitchen").id,
    )
    await hass.config_entries.async_reload(_group(hass, "physical").entry_id)
    assert fw_calls[-1][0] == fw_calls2[-1][0] == "release"


async def test_levels_published_when_limits_disabled(hass, esphome_entry, fw_calls):
    v = await _setup(hass, [esphome_entry], {"Rex": SH})
    r = er.async_get(hass)
    await _call(hass, "number", "set_value", entity_id="number.rex_shock_level", value=20)
    for x in ("number.rex_max_shock", "number.rex_longest_hold"):
        r.async_update_entity(x, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.config_entries.async_reload(v.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("number.rex_shock_level").state == "20"
    assert hass.states.get("sensor.rex_last_command").attributes["levels"]["shock"] == 20


async def test_esphome_not_ready(hass, esphome_entry, fw_calls):
    """ESPHome entities exist in the registry only; arrive later."""
    hass.states.async_remove("sensor.collar_transmitter_heard_packet")
    e, sid, dev, ent, area = v1(hass, esphome_entry)
    await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    st = next(s for s in hass.states.async_all("sensor") if s.attributes.get("collar_transmitter"))
    assert st.state == "offline"
    hass.states.async_set("sensor.collar_transmitter_radio", "SX127x")
    await hass.async_block_till_done()
    assert hass.states.get(st.entity_id).state == "online"
    hass.states.async_set("sensor.collar_transmitter_heard_packet", "1A2B3C4D|1|beep|1|5")
    await hass.async_block_till_done()
    assert not [f for f in hass.config_entries.flow.async_progress()]


async def test_switch_transmitter_hold_other_collar(hass, esphome_entry, esphome_entry2, fw_calls, fw_calls2):
    """Two collars share a transmitter: letting go of one must not leave the other's shock."""
    await _setup(hass, [esphome_entry], {"Rex": SH, "Bella": {**SH, "channel": 2}})
    a, b = _device(hass, "Rex").id, _device(hass, "Bella").id
    await _call(hass, DOMAIN, "press", collar=a, mode="shock", hold=True)
    await _call(hass, DOMAIN, "press", collar=b, mode="shock", hold=True)
    await _call(hass, "switch", "turn_off", entity_id="switch.bella_allow_shock")
    assert fw_calls[-1][0] == "release"


async def test_crash_after_everything(hass, esphome_entry, fw_calls):
    """Both v2 entries on disk, pending gone; registries still as in v1. Real registry reload."""
    e, sid, dev, ent, area = v1(hass, esphome_entry)
    d, _r = dr.async_get(hass), er.async_get(hass)
    tx = {sid["TxA"]: _tx_data(esphome_entry)}
    from types import MappingProxyType

    keys = {"k1": sid["R1"], "k2": sid["R2"], "k3": sid["R3"]}
    remotes = {
        s.subentry_id: {"name": s.title, "model": s.data["model"], "remote_id": s.data["remote_id"]}
        for s in e.subentries.values()
        if s.subentry_type == "remote"
    }
    coll = {
        s.subentry_id: {"name": s.title, **s.data, "remote": keys[s.data["remote"]]}
        for s in e.subentries.values()
        if s.subentry_type == "collar"
    }
    hass.config_entries.async_update_entry(
        e, version=2, unique_id="virtual", data={"group": "virtual", "remotes": remotes, "collars": coll}
    )
    object.__setattr__(e, "subentries", MappingProxyType({}))
    p = MockConfigEntry(
        domain=DOMAIN,
        title="Physical transmitters",
        unique_id="physical",
        version=2,
        data={"group": "physical", "transmitters": tx},
    )
    p.add_to_hass(hass)
    await hass.config_entries.async_setup(e.entry_id)
    await hass.async_block_till_done()
    assert e.state is ConfigEntryState.LOADED
    assert d.async_get(dev["TxA"]).config_entry_id == p.entry_id
    check(hass, dev, ent, area)
