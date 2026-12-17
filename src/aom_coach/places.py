"""Names for map points, relative to bases and buildings, because players cannot see coordinates."""
from __future__ import annotations

import math

from .analysis import fmt_time
from .mapdata import game_map_for

HOME_R = 60             # an order this close to a player's starting area is at their home base
LANDMARK_R = 45         # an order this close to a town center, fortress, tower or dock is at that building
LANDMARKS = {'town_center': 'town center', 'fortress': 'fortress', 'tower': 'tower', 'dock': 'dock'}


class Places:
    """Names for map points, relative to bases and buildings that existed at the time."""

    def __init__(self, bf, viewer: int | None = None):
        self.bf = bf
        self.viewer = viewer
        self.map = game_map_for(bf.replay)
        self.homes = self.map.homes

    def _owner(self, pid: int) -> str:
        return 'your' if pid == self.viewer else f"{self.bf.names[pid]}'s"

    def _candidates(self, xz, t: float) -> list[tuple[float, int, str, float]]:
        """(distance, owner, description, radius), nearest first."""
        cands = [(math.dist(home, xz), pid, f'{self._owner(pid)} home base', HOME_R)
                 for pid, home in self.homes.items()]
        cands += [(math.dist(b.xz, xz), b.owner, f'{self._owner(b.owner)} {LANDMARKS[b.kind]} from {fmt_time(b.at)}',
                   LANDMARK_R)
                  for b in self.bf.buildings if b.standing(t) and b.kind in LANDMARKS and not b.starting]
        return sorted(cands, key=lambda c: c[0])

    def name(self, xz, t: float) -> str:
        cands = self._candidates(xz, t)
        for d, owner, what, radius in cands:
            if d <= radius:
                # a building inside someone else's base says more with that base named
                host = next((pid for pid, home in self.homes.items()
                             if pid != owner and math.dist(home, xz) <= HOME_R), None)
                return what if host is None else f'{what}, in {self._owner(host)} home base'
        if feature := self.map.feature_name(xz, self._owner):
            return feature
        nearest: dict[int, str] = {}
        for _, pid, what, _ in cands:
            nearest.setdefault(pid, what)
        closest = list(nearest.values())[:2]
        if len(closest) == 2:
            return f'open ground between {closest[0]} and {closest[1]}'
        return f'open ground near {closest[0]}' if closest else 'open ground'
