"""Where things were: armies, economic sites and defenses over time, from the orders in a replay.

The replay has no unit positions, only orders. This module rebuilds an approximate picture:

  * villager vs army: units that were ever given a build order are villagers, and so is any group mostly made
    of villagers; units sent to fish are fishing ships; every other commanded unit is army (Norse infantry also build,
    so Norse armies are undercounted). Boats are units a player with a dock sent well out to sea and never far inland;
  * army positions: each army unit is assumed to be where it was last ordered to go (orders older than
    STALE_S are dropped; dead units are not known and keep counting until then);
  * sites: each player's economic buildings (town centers, drop-sites, farms, docks), clustered by distance;
    buildings count from when they were ordered until losses.py shows them gone or likely lost. Starting town centers
    and towers come from the replay's turn-0 world state;
  * defenses: towers and fortresses that can shoot a site's buildings. Sentry towers have no attack until Watch Tower
    is researched, so they only count from then.
"""
from __future__ import annotations

import bisect
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .analysis import fmt_span
from .commands import CommandType as T
from .construction import abandon_times, finish_times
from .losses import ASSUMPTIONS as LOSS_ASSUMPTIONS, APPLIED, PRODUCTION, find_losses, loss_review
from .mapdata import player_bases, tiles_from_shore
from .places import Places
from .replay import Replay, cached_on
from .training import research_finished, research_items

STALE_S = 240         # an army unit's last ordered point is trusted this long
SITE_LINK = 25          # economic buildings this close belong to one site
COVERED_SHARE = 0.5     # share of a site's value under tower or fortress fire for it to count as defended
ARMY_R = 40             # army units this close defend (or threaten) a point
UNIT_AREA = 2.25        # map area one army unit takes up in a group (about 1.5 map units apart)
MIN_GROUP = 5           # army units near a site for it to count as defended
MIN_RAID = 2            # army units in one order onto an enemy site to count as an attack (raids are small)
HIT_R = 25              # an order this close to any building of a site hits that site
REACH = 150             # an army group this far from a target, walking, could have raided it
PATH_UNSEEN = 0.5       # how much a site counts when no land route leads there (water or cliffs in between)
SAMPLE_S = 60
EPISODE_GAP_S = 90      # orders on one site this close together are one attack
SITE_VALUE = {'town_center': 5, 'drop_site': 4, 'dock': 2, 'farm': 1}
ARMING_TECHS = ('WatchTower', 'TzompantliWatchTower')  # enable the ranged attack of SentryTower, inactive by default
OFFSHORE_TILES = 3      # a unit sent this many tiles from land is a boat, for a player with a dock (shallows also count as water)
INLAND_TILES = 15       # unless it was ever sent further inland than this, beyond any ship's reach

ASSUMPTIONS = [
    'Positions come from ORDERS: an army unit is assumed to be where it was last sent (for up to 4 minutes); '
    'deaths are unknown, so counts after big fights are too high.',
    'Villagers are units that received a build order (and groups mostly made of them); Norse infantry also build, '
    'so Norse armies are undercounted. Units sent to fish are fishing ships, not army; warships count as army.',
    'Buildings count from when they were ordered (starting town centers and towers from the start) until shown gone '
    'or likely lost. Sentry towers have no attack until Watch Tower is researched, so before that they only give '
    'vision and do not count as defense.',
    f'Site value is a villager-work estimate: town center 5, drop-site 4, dock 2, farm 1. A site is defended when '
    f'{COVERED_SHARE:.0%} of its value is in range of armed towers/fortresses (an attack: when the attacked point '
    f'is), or {MIN_GROUP}+ army units are within {ARMY_R} tiles. A town center\'s own arrows are not counted, and '
    'a few towers do not stop a large army, so "defended" is not "safe".',
    'missed_raid_windows: each minute, a free army group of 10+ units is matched with the undefended enemy site in reach '
    'that had the most villagers, a site counting for less the further the army had to walk to it (nothing at the edge of '
    f'reach, a {REACH}-unit walk). villagers_there_est is the most the owner had gathering there during the window, by what '
    'they gathered, from the same rebuild of their economy as economy_review (their orders, so villagers who died unseen '
    'or walked off without an order are still counted); their_income_per_min_est is what those villagers brought in. '
    'Windows are ranked by villagers, less for distance, times how long the window stayed open.',
    'Walks are routes on the map (terrain.py): around cliffs, deep water, forests, mines, buildings and the target team\'s '
    'walls (the army\'s own team\'s walls have gates). A site whose team\'s walls close every land route from the army is '
    'walled off from it. Trees cut without an order naming them, and gates in enemy walls, are not known. '
    'Villagers within arrow range of one of their team\'s town centers are not counted as raid targets until the raider '
    'reaches the Mythic Age: it shoots for them and they can shelter in it.',
    *LOSS_ASSUMPTIONS,
]


def _xz(p) -> tuple[float, float]:
    return (p[0], p[2])


def disc_share_inside(d: float, r: float, s: float) -> float:
    """Share of a disc of radius s, its centre d from a circle's centre, that lies inside that circle of radius r."""
    if d + s <= r:
        return 1.0
    if d >= r + s:
        return 0.0
    if d + r <= s:
        return (r / s) ** 2
    c1 = max(-1.0, min(1.0, (d * d + r * r - s * s) / (2 * d * r)))
    c2 = max(-1.0, min(1.0, (d * d + s * s - r * r) / (2 * d * s)))
    lens = (r * r * math.acos(c1) + s * s * math.acos(c2)
            - 0.5 * math.sqrt(max(0.0, (-d + r + s) * (d + r - s) * (d - r + s) * (d + r + s))))
    return max(0.0, min(1.0, lens / (math.pi * s * s)))


@dataclass
class Building:
    owner: int
    name: str
    kind: str               # 'town_center', 'drop_site', 'farm', 'dock', 'tower', 'fortress', 'military', 'other'
    xz: tuple[float, float]
    at: float
    range: float = 0.0      # how far it shoots
    armed_at: float = 0.0   # when it can start shooting (inf = never in this game)
    starting: bool = False  # on the map at turn 0, not ordered
    id: int | None = None   # entity id, once an order has named the building
    lost_at: float = math.inf  # when it stopped standing, if known (see losses.py)
    ready: float = 0.0      # when it should have finished (see construction.py)
    abandoned_at: float | None = None  # when its last builder left it unfinished (see construction.py)

    def standing(self, t: float) -> bool:
        return self.at <= t <= self.lost_at


@dataclass
class Site:
    owner: int
    buildings: list[Building] = field(default_factory=list)

    def at(self, t: float) -> list[Building]:
        return [b for b in self.buildings if b.standing(t)]

    def centre(self, t: float | None = None) -> tuple[float, float]:
        bs = self.at(t) if t is not None else self.buildings
        bs = bs or self.buildings
        tc = [b for b in bs if b.kind == 'town_center']
        pts = [b.xz for b in (tc or bs)]
        return (sum(x for x, _ in pts) / len(pts), sum(z for _, z in pts) / len(pts))

    def distance(self, xz, t: float) -> float:
        return min((math.dist(b.xz, xz) for b in self.at(t)), default=float('inf'))

    def composition(self, t: float) -> dict[str, int]:
        return dict(Counter(b.kind for b in self.at(t)))

    def value(self, t: float) -> int:
        return sum(SITE_VALUE.get(b.kind, 0) for b in self.at(t))

    def label(self, t: float, names: dict[int, str], place=None) -> str:
        """What the site holds and where: at `place(xz, t)` (a Places.name) when given, otherwise at its coordinates."""
        c = self.composition(t)
        parts = [f'{n} {k.replace("_", " ")}{"s" if n > 1 else ""}' for k, n in sorted(c.items(), key=lambda x: -x[1])]
        x, z = self.centre(t)
        return f'{names[self.owner]}: {", ".join(parts)} at {place((x, z), t) if place else f"({x:.0f},{z:.0f})"}'


def building_kind(p) -> str:
    t = p.unittypes
    if 'AbstractTownCenter' in t:
        return 'town_center'
    if 'AbstractFarm' in t:
        return 'farm'
    if 'AbstractDock' in t:
        return 'dock'
    if 'AbstractTower' in t:
        return 'tower'
    if 'AbstractFortress' in t:
        return 'fortress'
    if 'Dropsite' in t:
        return 'drop_site'
    if 'LogicalTypeMilitaryProductionBuilding' in t:
        return 'military'
    return 'other'


def _fire_range(p) -> float:
    """How far a building's arrows (or beam) reach; melee attacks do not count."""
    return max((float(a.findtext('maxrange') or 0) for a in p.node.findall('protoaction')
                if (a.findtext('name') or '').endswith('Attack') and a.findtext('name') != 'HandAttack'), default=0.0)


def _towers_armed_at(replay: Replay, pid: int) -> float:
    """When the player's sentry towers can shoot: when Watch Tower finishes researching."""
    finished = research_finished(replay, pid)
    return min((finished[n] for n in ARMING_TECHS if n in finished), default=math.inf)


class Battlefield:
    def __init__(self, replay: Replay):
        self.replay = replay
        self.data = replay.data
        self.players = {p.id: p for p in replay.players}
        self.names = {p.id: p.name for p in replay.players}
        self.team = {p.id: p.team for p in replay.players}
        self.buildings: list[Building] = []
        self.villagers: dict[int, set[int]] = {}
        self.moves: dict[int, list[tuple[float, int, tuple[float, float]]]] = defaultdict(list)  # player -> (t, unit, xz)
        self.groups: list[tuple[float, int, int, tuple[float, float]]] = []  # (t, player, n_army_units, xz)
        self.fishing: dict[int, set[int]] = {}   # player -> units sent to fish, which are not army
        self.boats: dict[int, set[int]] = {}     # player -> other boats: warships and transports, still army
        self.boat_groups: list[tuple[float, int, int, tuple[float, float]]] = []  # (t, player, n_boats, xz)
        self._army_cache: dict = {}
        self._attacks_cache: dict[int, list[dict]] = {}
        self._missed_raids_cache: dict[int, list[dict]] = {}
        armed = {p.id: _towers_armed_at(replay, p.id) for p in replay.players}
        ready, abandoned = finish_times(replay), abandon_times(replay)

        def building(owner: int, pr, xz, at: float, starting: bool = False) -> Building:
            return Building(owner, pr.name, building_kind(pr), xz, at, _fire_range(pr),
                            max(at, armed[owner]) if pr.name == 'SentryTower' else at, starting)
        for e in replay.world:
            if e.owner in self.players and (pr := self.data.proto(e.proto_id)) and building_kind(pr) in ('town_center', 'tower'):
                self.buildings.append(building(e.owner, pr, (e.x, e.z), 0.0, starting=True))
                self.buildings[-1].id = e.id
        for p in replay.players:
            for c in replay.commands_for(p.id):
                if c.type == T.BUILD and c.pos and (pr := self.data.proto(c.proto_id)):
                    self.buildings.append(building(p.id, pr, _xz(c.pos), c.seconds))
                    self.buildings[-1].ready = ready.get(id(c), c.seconds)
                    self.buildings[-1].abandoned_at = abandoned.get(id(c))
        self._enemy_buildings: dict[int | None, list[tuple[float, float, float, float]]] = {
            tm: [(b.xz[0], b.xz[1], b.at, b.lost_at) for b in self.buildings if self.team[b.owner] != tm]
            for tm in set(self.team.values())
        }
        fish = {e.id for e in replay.world if (pr := self.data.proto(e.proto_id)) and 'FishResource' in pr.unittypes}
        shore = tiles_from_shore(replay)
        for p in replay.players:
            cmds = replay.commands_for(p.id)
            tasks = [c for c in cmds if c.type == T.TASK and c.units]
            self.fishing[p.id] = {u for c in tasks if c.target_unit in fish for u in c.units}
            # units sent right next to an enemy building are army, even if they once built (Norse infantry do)
            hostile = {u for c in tasks if c.points and self._near_enemy_building(p.id, _xz(c.points[0]), c.seconds)
                       for u in c.units}
            vil = {u for c in cmds if c.type == T.BUILD for u in c.units} - hostile
            changed = True
            while changed:  # groups mostly made of villagers are villagers
                changed = False
                for c in tasks:
                    s = set(c.units) - hostile
                    if s & vil and not s <= vil and len(s & vil) >= len(s) / 2:
                        vil |= s
                        changed = True
            self.villagers[p.id] = vil
            # a task order naming a building sets its rally point: it is not a unit moving
            not_army = vil | self.fishing[p.id] | {c.units[0] for c in cmds if c.type in PRODUCTION and c.units} \
                | {b.id for b in self.buildings if b.owner == p.id and b.id is not None}
            # other boats, for a player with a dock: sent well out to sea, and never far inland
            if any(b.owner == p.id and b.kind == 'dock' for b in self.buildings):
                furthest = defaultdict(lambda: -math.inf)  # unit -> most tiles out to sea of any order
                nearest = defaultdict(lambda: math.inf)    # unit -> least, negative inland
                for c in tasks:
                    if c.points:
                        d = shore(_xz(c.points[0]))
                        for u in c.units:
                            furthest[u], nearest[u] = max(furthest[u], d), min(nearest[u], d)
                self.boats[p.id] = {u for u in furthest if furthest[u] >= OFFSHORE_TILES and nearest[u] >= -INLAND_TILES} \
                    - not_army
            else:
                self.boats[p.id] = set()
            for c in tasks:
                if not c.points:
                    continue
                army = [u for u in c.units if u not in not_army]
                if not army:
                    continue
                xz = _xz(c.points[0])
                for u in army:
                    self.moves[p.id].append((c.seconds, u, xz))
                self.groups.append((c.seconds, p.id, len(army), xz))
                if boats := sum(u in self.boats[p.id] for u in army):
                    self.boat_groups.append((c.seconds, p.id, boats, xz))
        self._move_times = {pid: [s for s, _, _ in ms] for pid, ms in self.moves.items()}
        self.walls = [b for b in self.buildings if (pr := self.data.find(b.name)) and 'AbstractWall' in pr.unittypes]
        self.sites = self._cluster()
        self.losses = find_losses(replay, self.buildings)
        # building id -> (lost, next named by its owner): a town center rebuilt on its settlement keeps its id
        down = {x.id: x for x in self.losses if x.id is not None and x.confidence in APPLIED}
        used = defaultdict(list)
        for c in replay.commands:
            for u in c.units:
                if u in down and c.player == down[u].owner:
                    used[u].append(c.seconds)
        self.downtime: dict[int, tuple[float, float]] = {
            i: (x.lost_at, min((t for t in used[i] if t > x.lost_at), default=math.inf)) for i, x in down.items()}

    def _near_enemy_building(self, pid: int, xz, t: float, r: float = 25) -> bool:
        x, z = xz
        r2 = r * r
        return any(at <= t <= lost_at and abs(bx - x) <= r and abs(bz - z) <= r
                   and (bx - x) ** 2 + (bz - z) ** 2 <= r2
                   for bx, bz, at, lost_at in self._enemy_buildings[self.team[pid]])

    def _cluster(self) -> list[Site]:
        sites = []
        eco = ('town_center', 'drop_site', 'farm', 'dock')
        for pid in self.players:
            bs = [b for b in self.buildings if b.owner == pid and b.kind in eco]
            parent = list(range(len(bs)))

            def find(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return i
            for i in range(len(bs)):
                for j in range(i + 1, len(bs)):
                    if math.dist(bs[i].xz, bs[j].xz) <= SITE_LINK:
                        parent[find(i)] = find(j)
            groups = defaultdict(list)
            for i, b in enumerate(bs):
                groups[find(i)].append(b)
            sites += [Site(pid, sorted(g, key=lambda b: b.at)) for g in groups.values()]
        return sites

    # --- queries ---------------------------------------------------------------------------------

    def army_at(self, pid: int, t: float) -> dict[int, tuple[float, float]]:
        """unit -> last ordered point, for orders in (t - STALE_S, t]."""
        key = (pid, round(t, 1))
        if key not in self._army_cache:
            if hasattr(self, '_move_times'):
                times = self._move_times.get(pid, [])
                lo = bisect.bisect_right(times, t - STALE_S)
                hi = bisect.bisect_right(times, t)
                self._army_cache[key] = {u: xz for _, u, xz in self.moves[pid][lo:hi]}
            else:
                pos = {}
                for s, u, xz in self.moves[pid]:
                    if s > t:
                        break
                    if s > t - STALE_S:
                        pos[u] = xz
                    else:
                        pos.pop(u, None)
                self._army_cache[key] = pos
        return self._army_cache[key]

    def army_near(self, pids, xz, t: float, r: float = ARMY_R) -> int:
        return sum(1 for pid in pids for p in self.army_at(pid, t).values() if math.dist(p, xz) <= r)

    def army_in_area(self, pids, xz, t: float, r: float, active_s: float = 0.0) -> float:
        """Army units inside a god power's circle: the most at any order while it is active, from t to t + active_s.
        Units sent to one point stand spread over a disc (UNIT_AREA each), so a group on the circle's edge is partly in."""
        times = [t] + sorted({s for pid in pids for s, _, _ in self.moves[pid] if t < s <= t + active_s})
        return max(self._in_circle(pids, xz, s, r) for s in times)

    def _in_circle(self, pids, xz, t: float, r: float) -> float:
        inside = 0.0
        for pid in pids:
            for point, n in Counter(self.army_at(pid, t).values()).items():
                inside += n * disc_share_inside(math.dist(point, xz), r, math.sqrt(n * UNIT_AREA / math.pi))
        return inside

    def army_groups(self, pid: int, t: float) -> list[tuple[int, tuple[float, float]]]:
        """Clusters of a player's army (size, centre) at time t."""
        pts = list(self.army_at(pid, t).values())
        clusters: list[list[tuple[float, float]]] = []
        for p in pts:
            for c in clusters:
                if math.dist(c[0], p) <= ARMY_R:
                    c.append(p)
                    break
            else:
                clusters.append([p])
        out = []
        for c in clusters:
            out.append((len(c), (sum(x for x, _ in c) / len(c), sum(z for _, z in c) / len(c))))
        return sorted(out, reverse=True)

    def buildings_near(self, pids, xz, t: float, r: float) -> list[Building]:
        return [b for b in self.buildings if b.owner in pids and b.standing(t) and math.dist(b.xz, xz) <= r]

    def nearest_base(self, xz, t: float) -> tuple[int | None, float]:
        """Owner of the closest economic site and its distance."""
        best = (None, float('inf'))
        for s in self.sites:
            if s.at(t):
                d = math.dist(s.centre(t), xz)
                if d < best[1]:
                    best = (s.owner, d)
        return best

    def team_ids(self, team: int) -> list[int]:
        return [pid for pid, tm in self.team.items() if tm == team]

    def site_defense(self, site: Site, t: float, xz=None) -> dict:
        """How defended a site was. With `xz` (a point being attacked), towers must reach that point."""
        team = self.team[site.owner]
        towers = [b for b in self.buildings if self.team[b.owner] == team and b.standing(t) and b.kind in ('tower', 'fortress')]
        armed = [b for b in towers if b.armed_at <= t]
        unarmed = [b for b in towers if b.armed_at > t]
        reach = lambda shooters, p: any(math.dist(b.xz, p) <= b.range for b in shooters)
        built = [b for b in site.at(t) if b.kind in SITE_VALUE]
        total = sum(SITE_VALUE[b.kind] for b in built)
        share = sum(SITE_VALUE[b.kind] for b in built if reach(armed, b.xz)) / total if total else 0.0
        under_fire = reach(armed, xz) if xz is not None else share >= COVERED_SHARE
        army = self.army_near(self.team_ids(team), site.centre(t), t)
        return {'army_units_near': army, 'share_in_tower_range': round(share, 2),
                'unarmed_sentry_towers': sum(1 for u in unarmed if any(reach([u], b.xz) for b in built)),
                'defended': army >= MIN_GROUP or under_fire}

    def open_to_raid(self, site: Site, t: float, origin, raider: int) -> bool:
        """Whether the raider's units setting out from `origin` could have walked into a site: nothing defended it (see
        site_defense), and its team's walls did not close every land route there. A site with no land route at all
        (water or cliffs in between) is open: see _path."""
        from .terrain import terrain_for  # it builds on this module
        if self.site_defense(site, t)['defended']:
            return False
        return not terrain_for(self.replay).walled_off(t, raider, tuple(self.team_ids(self.team[site.owner])), origin,
                                                       site.centre(t))

    def walk(self, site: Site, t: float, origin, raider: int, within: float = math.inf) -> float | None:
        """How far the raider's units walked from `origin` to a site, in map units, around the map and the site team's
        walls; None when there was no land route, or none within `within`."""
        from .terrain import terrain_for
        terrain = terrain_for(self.replay)
        found = terrain.route(terrain.blocked(t, raider), origin, site.centre(t), within)
        return found[0] if found else None


def battlefield_for(replay: Replay) -> Battlefield:
    """The replay's one Battlefield: it takes a while to build and does not change afterwards."""
    return cached_on(replay, 'battlefield', lambda: Battlefield(replay))


# --- vulnerability report ----------------------------------------------------------------------

def _episodes(events: list[dict], key, gap: float = EPISODE_GAP_S) -> list[dict]:
    """Merge events on the same key that are less than `gap` seconds apart."""
    out, last = [], {}
    for e in sorted(events, key=lambda e: e['t']):
        k = key(e)
        if k in last and e['t'] - last[k]['t_end'] <= gap:
            ep = last[k]
            ep['t_end'] = e['t']
            ep['enemy_units_peak'] = max(ep['enemy_units_peak'], e['enemy_units'])
            ep['orders'] += 1
            ep['undefended_orders'] += not e['defended']
        else:
            ep = {**e, 't_end': e['t'], 'enemy_units_peak': e['enemy_units'], 'orders': 1,
                  'undefended_orders': int(not e['defended'])}
            out.append(ep)
            last[k] = ep
    return out


def attacks_on(bf: Battlefield, team: int, place=None) -> list[dict]:
    """Episodes of enemy army orders onto a team's sites, with how defended each was. `place` names sites (Site.label)."""
    cache = getattr(bf, '_attacks_cache', None)
    if cache is None:
        cache = bf._attacks_cache = {}
    if team not in cache:
        mine = bf.team_ids(team)
        foes = [pid for pid in bf.players if pid not in mine]
        sites_by_id = {id(s): s for s in bf.sites}
        hits = []
        for t, pid, n, xz in bf.groups:
            if pid not in foes or n < MIN_RAID:
                continue
            for s in bf.sites:
                if s.owner in mine and s.distance(xz, t) <= HIT_R:
                    d = bf.site_defense(s, t, xz)
                    groups = [(g, pid2) for pid2 in mine for g in bf.army_groups(pid2, t) if g[0] >= MIN_GROUP]
                    near = min(groups, key=lambda g: math.dist(g[0][1], xz), default=None)
                    hits.append({'t': t, 'site': id(s), 'attacker': bf.names[pid], 'attacker_id': pid, 'xz': xz, 'enemy_units': n,
                                 'defended': d['defended'], 'defense': d,
                                 'nearest_team_army': (f'{bf.names[near[1]]}: {near[0][0]} units, '
                                                       f'{math.dist(near[0][1], xz):.0f} tiles away') if near else 'none',
                                 'value': s.value(t)})
                    break
        attacks = _episodes(hits, key=lambda e: (e['site'], e['attacker']))
        for a in attacks:
            a['site_obj'] = sites_by_id[a.pop('site')]
        cache[team] = attacks
    return [{**a, 'site': a['site_obj'].label(a['t'], bf.names, place)} for a in cache[team]]


def _exposed(replay: Replay, bf: Battlefield, site: Site, t: float, raider: int) -> Counter:
    """Villagers gathering at a site that a raid by `raider` could get at, by what they gather. Those within arrow range
    of one of their team's town centers are left out, since it shoots for them and they can shelter in it, until the
    raider reaches the Mythic Age."""
    from .gathering import gathering_for  # it builds on this module
    team = bf.team[site.owner]
    mythic_at = next((r.finished for r in research_items(replay)[raider] if r.tech.is_age_up and r.tech.techtype == 'MythicAge'),
                     math.inf)
    safe = [] if t >= mythic_at else [(b.xz, b.range) for b in bf.buildings if b.kind == 'town_center'
                                      and bf.team[b.owner] == team and b.ready <= t and b.standing(t)]
    return gathering_for(replay, bf.players[site.owner]).working_at(site, t, safe)


def _found_there(replay: Replay, bf: Battlefield, w: dict, raider: int) -> None:
    """Adds what a raid in a stretch would have found: the most exposed villagers at the site, and their income a minute."""
    from .gathering import gathering_for
    w['villagers'] = max((_exposed(replay, bf, w['site'], t, raider) for t in range(int(w['t']), int(w['t_end']) + 1, SAMPLE_S)),
                         key=lambda working: sum(working.values()))
    w['income'] = sum(w['villagers'].values()) * gathering_for(replay, bf.players[w['site'].owner]).income_per_villager(w['t']) * 60


def missed_raids(replay: Replay, team: int) -> list[dict]:
    """Stretches when a free army group of a team had an undefended enemy site within a REACH walk, best first. What a
    raid would have found there is the owner's exposed villagers at the site, from their rebuilt economy; a site further
    from the army counts for less, since the walk keeps the army from everything else and leaves its own base open."""
    bf = battlefield_for(replay)
    cache = getattr(bf, '_missed_raids_cache', None)
    if cache is None:
        cache = bf._missed_raids_cache = {}
    if team in cache:
        return list(cache[team])
    mine = bf.team_ids(team)
    foes = [pid for pid in bf.players if pid not in mine]
    closeness = lambda d: 1 - d / REACH
    missed = []
    for t in range(SAMPLE_S * 3, int(replay.duration_seconds) + 1, SAMPLE_S):
        for pid in mine:
            best_by_site = {}
            for size, gxz in bf.army_groups(pid, t):
                if size < 2 * MIN_GROUP or bf.army_near(foes, gxz, t) >= MIN_GROUP:
                    continue  # too small, or already fighting
                open_sites = [(sum(_exposed(replay, bf, s, t, pid).values()) * closeness(d), s.value(t), d, s) for s in bf.sites
                              if s.owner in foes and s.value(t) >= 5 and s.distance(gxz, t) <= REACH
                              and not bf.site_defense(s, t)['defended']
                              and (d := bf.walk(s, t, gxz, pid, within=REACH)) is not None]
                if open_sites:
                    score, value, d, s = max(open_sites, key=lambda found: found[:2])
                    row = {'t': t, 'site': s, 'raider': bf.names[pid], 'raider_id': pid, 'enemy_units': size,
                           'defended': False, 'distance': round(d), 'value': value}
                    prev = best_by_site.get(id(s))
                    if prev is None or (score, size) > prev[0]:
                        best_by_site[id(s)] = ((score, size), row)
            missed.extend(row for _, row in best_by_site.values())
    windows = _episodes(missed, key=lambda e: (id(e['site']), e['raider']), gap=SAMPLE_S * 1.5)
    for w in windows:
        _found_there(replay, bf, w, w['raider_id'])
    # villagers, less for a long walk, times the minutes the window stayed open
    cache[team] = sorted(
        windows, key=lambda w: (-sum(w['villagers'].values()) * closeness(w['distance']) * w['orders'], -w['value']))
    return list(cache[team])


def _path(replay: Replay, bf: Battlefield, player, site: Site, t: float, home) -> tuple[float, str]:
    """How much a site counts for the way there from `home` at a time, and the way in words: the land route around
    cliffs, water, forests, buildings and walls, at the player's median army speed. A site with no land route counts
    for less: only boats could get there."""
    from .raid_response import army_speed  # it builds on this module
    walk = bf.walk(site, t, home, player.id)
    if walk is None:
        return PATH_UNSEEN, 'no way there by land from your base (water or cliffs in between): only by boat'
    return 1.0, f'about {round(walk / army_speed(replay, player.id, t))} s for your army to walk there from your base'


def open_stretches(replay: Replay, player, min_villagers: int, start_s: int = SAMPLE_S * 3) -> list[dict]:
    """Stretches from `start_s` when an enemy site stood open to a raid from the player's base with exposed villagers
    gathering at it, wherever the player's army was, best first: with better scouting or a raiding force, the chance
    was there to find."""
    bf = battlefield_for(replay)
    home = player_bases(replay)[player.id]
    foes = [pid for pid in bf.players if bf.team[pid] != player.team]
    found = [{'t': t, 'site': s, 'enemy_units': n, 'defended': False}
             for t in range(start_s, int(replay.duration_seconds) + 1, SAMPLE_S) for s in bf.sites
             if s.owner in foes and s.value(t) >= 5 and (n := sum(_exposed(replay, bf, s, t, player.id).values())) >= min_villagers
             and bf.open_to_raid(s, t, home, player.id)]
    stretches = _episodes(found, key=lambda e: id(e['site']), gap=SAMPLE_S * 1.5)
    for w in stretches:
        _found_there(replay, bf, w, player.id)
        w['path_counts'], w['path'] = _path(replay, bf, player, w['site'], w['t'], home)
    # villagers times the minutes it stood open, less where a path there is unsure
    return sorted(stretches, key=lambda w: -sum(w['villagers'].values()) * w['orders'] * w['path_counts'])


def vulnerability(replay: Replay, player, limit: int = 8, place=None) -> dict:
    """See the vulnerability tool. `place` names sites instead of giving their coordinates (Site.label)."""
    bf = battlefield_for(replay)
    mine = bf.team_ids(player.team)
    attacks = attacks_on(bf, player.team, place)
    attacks.sort(key=lambda a: (-(a['undefended_orders'] > 0) * a['value'] * a['enemy_units_peak'], a['t']))
    attack_rows = [{'when': fmt_span(a['t'], a['t_end']), 'site': a['site'],
                    'site_value': a['value'], 'attacker': a['attacker'], 'enemy_units_peak': a['enemy_units_peak'],
                    'undefended_orders': f'{a["undefended_orders"]}/{a["orders"]}',
                    'tracked_site_buildings_lost': sum(a['t'] <= b.lost_at <= a['t_end'] + EPISODE_GAP_S
                                                   for b in a['site_obj'].buildings),
                    'defense_at_first_order': a['defense'], 'nearest_team_army': a['nearest_team_army']}
                   for a in attacks[:limit]]

    window_rows = [{'when': fmt_span(w['t'], w['t_end']), 'target': w['site'].label(w['t'], bf.names, place), 'target_value': w['value'],
                    'villagers_there_est': dict(w['villagers'].most_common()),
                    'their_income_per_min_est': int(round(w['income'], -1)),
                    'free_army': f'{w["raider"]}: {w["enemy_units_peak"]} units, {w["distance"]} tiles away'}
                   for w in missed_raids(replay, player.team)[:limit]]

    # how exposed each of our sites was over the game
    end = replay.duration_seconds
    exposure = []
    for s in bf.sites:
        if s.owner not in mine:
            continue
        samples = undefended = 0
        t = s.buildings[0].at + SAMPLE_S
        while t <= end:
            if s.value(t) >= 5:
                samples += 1
                undefended += not bf.site_defense(s, t)['defended']
            t += SAMPLE_S
        if samples:
            exposure.append({'site': s.label(end, bf.names, place), 'value': s.value(end),
                             'undefended_share': f'{undefended}/{samples} minutes'})
    exposure.sort(key=lambda e: -e['value'])
    lost = loss_review(bf.losses, bf.team, bf.names, player.team, place or Places(bf, player.id).name)
    return {'player': player.name, 'assumptions': ASSUMPTIONS,
            'attacks_on_your_team': attack_rows, 'buildings_lost': lost, 'missed_raid_windows': window_rows,
            'your_team_site_exposure': exposure[:limit]}
