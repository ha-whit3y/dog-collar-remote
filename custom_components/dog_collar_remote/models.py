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

from .const import MODE_BEEP, MODE_SHOCK, MODE_VIBRATE


@dataclass(frozen=True)
class RemoteModel:
    """What one kind of handheld remote (and its collars) can do."""

    key: str                    # stored in the config; never change it
    number: str                 # model number, without a brand: "DT-61(2/3)"
    brands: tuple[str, ...]     # everyone who sells it
    channels: int               # highest channel its remote has
    levels: dict[str, int]      # command -> highest level, in display order

    @property
    def name(self) -> str:
        """Default name of a virtual transmitter: the model number, no brand."""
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

MODELS: dict[str, RemoteModel] = {m.key: m for m in (DT61,)}

# The model of anything the firmware's "Heard packet" sensor reports. It only
# decodes the DT-61's signal for now, so there is nothing to choose yet.
HEARD_MODEL = DT61
