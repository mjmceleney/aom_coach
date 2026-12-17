"""What each player ordered, worked out once per replay and shared by the report, the digest and the reviews.

Cancelled train and research orders are left out (see Replay.cancelled). Times are when the order was given, in
seconds, and every list is in the order given.

Not for training.py or what it builds on (construction, the battlefield): those run while the cancelled orders are
still being found.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .commands import CommandType as T
from .gamedata import Power, Proto, Tech
from .replay import Replay, cached_on


@dataclass
class PlayerFacts:
    trained: list[tuple[float, Proto]] = field(default_factory=list)
    built: list[tuple[float, Proto]] = field(default_factory=list)
    auto_queue_toggles: list[tuple[float, Proto]] = field(default_factory=list)
    researched: list[tuple[float, Tech]] = field(default_factory=list)  # each tech once, at its first order
    pre_queued: set[str] = field(default_factory=set)                   # techs whose first order was pre-queued
    # god powers, with the (x, z) they were cast at (None when cast on a unit)
    casts: list[tuple[float, Power, tuple[float, float] | None]] = field(default_factory=list)

    @property
    def researched_at(self) -> dict[str, float]:
        """Tech name -> when it was first ordered."""
        return {tech.name: seconds for seconds, tech in self.researched}

    def cast_times(self, power_name: str) -> list[float]:
        return [seconds for seconds, power, _ in self.casts if power.name == power_name]


def player_facts(replay: Replay) -> dict[int, PlayerFacts]:
    """Player id -> what they ordered."""
    def _build():
        data, cancelled = replay.data, replay.cancelled
        out = {p.id: PlayerFacts() for p in replay.players}
        for c in replay.commands:
            facts = out.get(c.player)
            if facts is None or id(c) in cancelled:
                continue
            if c.type == T.TRAIN and (proto := data.proto(c.proto_id)):
                facts.trained.append((c.seconds, proto))
            elif c.type == T.BUILD and (proto := data.proto(c.proto_id)):
                facts.built.append((c.seconds, proto))
            elif c.type == T.AUTOQUEUE and (proto := data.proto(c.proto_id)):
                facts.auto_queue_toggles.append((c.seconds, proto))
            elif c.type in (T.RESEARCH, T.RESEARCH_QUEUED) and (tech := data.tech(c.tech_id)):
                if all(tech.name != earlier.name for _, earlier in facts.researched):
                    facts.researched.append((c.seconds, tech))
                    if c.type == T.RESEARCH_QUEUED:
                        facts.pre_queued.add(tech.name)
            elif c.type == T.USE_POWER and c.is_god_power and (power := data.power(c.power_id)):
                pos = c.pos or (c.points[0] if c.points else None)
                facts.casts.append((c.seconds, power, (pos[0], pos[2]) if pos else None))
        return out
    return cached_on(replay, 'facts', _build)
