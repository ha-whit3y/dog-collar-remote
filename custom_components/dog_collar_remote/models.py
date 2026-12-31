"""The remotes this project can reproduce: one definition per model.

A "virtual transmitter" (hub.Remote) is one handheld remote being reproduced;
its model is one of the entries in MODELS below. The model says what the
collars can do, and everything else follows from it: which entities a collar
gets, how far its dials go, and which buttons the dashboard card shows.

Same remote, different brand on the box? These collars are widely sold as
white label. Don't add a second model then: add the name to `sold_as`.

Rule: only models that were tested with a real collar go in here.
"""

from __future__ import annotations

from dataclasses import dataclass

from .const import MODE_BEEP, MODE_SHOCK, MODE_VIBRATE


@dataclass(frozen=True)
class RemoteModel:
    """What one kind of handheld remote (and its collars) can do."""

    key: str                                # stored in the config; never change it
    sold_as: tuple[tuple[str, str], ...]    # (brand, model number), first = main name
    channels: int                           # highest channel its protocol allows
    levels: dict[str, int]                  # command -> highest level, in display order

    @property
    def name(self) -> str:
        """Main name, e.g. "Jugbow DT-612"."""
        return " ".join(self.sold_as[0])

    @property
    def names(self) -> list[str]:
        """Every name it's sold under."""
        return [" ".join(n) for n in self.sold_as]

    @property
    def brands(self) -> str:
        """All brands, for the device page: "Jugbow" or "Jugbow / Other"."""
        return " / ".join(dict.fromkeys(brand for brand, _ in self.sold_as))

    @property
    def number(self) -> str:
        """Model number of the main name, e.g. "DT-612"."""
        return self.sold_as[0][1]

    @property
    def modes(self) -> tuple[str, ...]:
        """The commands it has, in display order."""
        return tuple(self.levels)


DT612 = RemoteModel(
    key="dt612",
    sold_as=(
        ("Jugbow", "DT-612"),
        # The 3-collar set (Amazon model number AC133-GN). It is the same product:
        # it even has Jugbow logos on it, and its remote is heard the same way.
        ("HapTop", "DT-613"),
        # Confirmed identical under another brand? Add it here: ("Brand", "Model"),
    ),
    # The 2-collar remote uses channels 1-2, the 3-collar one 1-3. The packet
    # has room for more.
    channels=8,
    levels={MODE_BEEP: 8, MODE_VIBRATE: 16, MODE_SHOCK: 99},
)

MODELS: dict[str, RemoteModel] = {m.key: m for m in (DT612,)}

# The model of anything the firmware's "Heard packet" sensor reports. It only
# decodes the DT-612's signal for now, so there is nothing to choose yet.
HEARD_MODEL = DT612
