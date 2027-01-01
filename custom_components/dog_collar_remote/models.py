"""The remotes this project can reproduce: one definition per model.

A "virtual transmitter" (hub.Remote) is one handheld remote being reproduced;
its model is one of the entries in MODELS below. The model says what the
collars can do, and everything else follows from it: which entities a collar
gets, how far its dials go, and which buttons the dashboard card shows.

Same remote, different brand on the box? These collars are widely sold as
white label. Don't add a second model then: add the brand to `brands`.

Rule: only models that were tested with a real collar go in here.
"""

from __future__ import annotations

from dataclasses import dataclass

from .const import MODE_BEEP, MODE_LIGHT, MODE_SHOCK, MODE_VIBRATE


@dataclass(frozen=True)
class RemoteModel:
    """What one kind of handheld remote (and its collars) can do."""

    key: str                    # stored in the config; never change it
    number: str                 # model number, without a brand: "DT-61(2/3)"
    brands: tuple[str, ...]     # everyone who sells it
    channels: int               # highest channel its remote has
    levels: dict[str, int]      # command -> highest level, in display order;
                                # 0 = the command has no level (no dial)
    protocol: str = ""          # firmware protocol; "" = the DT-61's (action "send")
    id_digits: int = 8          # length of its remote ID, in hex digits
    can_pair: bool = False      # a collar in pairing mode learns from any command,
                                # so Home Assistant can pair it ("Pair collar")

    @property
    def name(self) -> str:
        """Default name of a virtual transmitter."""
        # Sold by one brand, or a bare number ("880") that says nothing by
        # itself: with the brand. Else just the number, as with the DT-61.
        if len(self.brands) == 1 or self.number.isdigit():
            return f"{self.brands[0]} {self.number}"
        return self.number

    @property
    def maker(self) -> str:
        """All brands, e.g. "Jugbow / HapTop"."""
        return " / ".join(self.brands)

    @property
    def full_name(self) -> str:
        """Brands and number, so people recognize theirs."""
        return f"{self.maker} {self.number}"

    @property
    def dials(self) -> tuple[str, ...]:
        """The commands that have a level to set."""
        return tuple(m for m, top in self.levels.items() if top > 0)

    @property
    def modes(self) -> tuple[str, ...]:
        """The commands it has, in display order."""
        return tuple(self.levels)


# One remote, sold in several packs. The number on the box is DT-61 plus the
# number of collars in it: DT-612 (2 collars), DT-613 (3). Tested: a Jugbow
# DT-612 and a HapTop DT-613 (Amazon model AC133-GN, with Jugbow logos on it).
# NOT the same: the DT-61C, which has other level ranges.
DT61 = RemoteModel(
    key="dt612",
    number="DT-61(2/3)",
    brands=("Jugbow", "HapTop"),    # another brand, confirmed identical? Add it here
    channels=3,
    levels={MODE_BEEP: 8, MODE_VIBRATE: 16, MODE_SHOCK: 99},
)

# Tested: a SLOPEHILL 880 (FCC ID 2BMJH-880; the 2-collar pack is also numbered
# 8802). Made by CaiXianlin, the name the same collars are known by elsewhere.
# Light: the collar's lamp goes on, or off again, with each press.
SLOPEHILL880 = RemoteModel(
    key="caixianlin880",
    number="880",
    brands=("SLOPEHILL", "CaiXianlin"),
    channels=3,
    levels={MODE_BEEP: 0, MODE_VIBRATE: 99, MODE_LIGHT: 0, MODE_SHOCK: 99},
    protocol="caixianlin",
    id_digits=4,
    can_pair=True,
)

# A BLACKDOG OT9 (FCC ID 2AYAF-OT9, made by Shenzhen Smartpet Technology).
OT9 = RemoteModel(
    key="smartpet_ot9",
    number="OT9",
    brands=("BLACKDOG",),
    channels=2,
    levels={MODE_BEEP: 8, MODE_VIBRATE: 16, MODE_LIGHT: 0, MODE_SHOCK: 99},
    protocol="smartpet",
    id_digits=10,
)

MODELS: dict[str, RemoteModel] = {m.key: m for m in (DT61, SLOPEHILL880, OT9)}


def model_for_protocol(protocol: str) -> RemoteModel | None:
    """The model whose signal this is ("" = the DT-61's), for a remote that was heard."""
    return next((m for m in MODELS.values() if m.protocol == protocol), None)


def normalize_remote_id(text: str, digits: int = 8) -> str | None:
    """'1a 2b 3c 4d', '0x1A2B3C4D', '1A:2B:3C:4D' -> '1A2B3C4D'; None if invalid."""
    t = text.strip()
    if t[:2].lower() == "0x":
        t = t[2:]
    hexdigits = "".join(c for c in t if c not in " :-")
    if len(hexdigits) != digits or any(c not in "0123456789abcdefABCDEF" for c in hexdigits):
        return None
    return hexdigits.upper()


def offer_id(model: RemoteModel, remote_id: str, channel: int) -> str:
    """Unique ID of the Discovered offer for a remote + channel.

    (The DT-61's have no model in them: "Ignore" from before 3.1 still counts.)
    """
    prefix = "" if model is DT61 else f"{model.key}_"
    return f"collar_{prefix}{remote_id}_{channel}"
