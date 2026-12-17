"""Economy review: window timelines, near-base resource pools, food-switch check and flags built from Gathering."""
from __future__ import annotations

from collections import Counter

from .analysis import WINDOW_S, fmt_time
from .battlefield import attacks_on
from .commands import CommandType as T
from .economy import SOURCES
from .gathering import ASSUMPTIONS, LAND, POOLED, Gathering
from .mapdata import game_map_for
from .replay import Replay
from .trade import gold_without_trade

RESOURCE_OF = {s: SOURCES[s][1] for s in (*LAND, 'fish')}
INCOME_SOURCES = (*LAND, 'fish', 'trade')
RESOURCES = ('Food', 'Wood', 'Gold')

# flags
ALLOCATION_GAP = 0.2        # a resource's share of spending this far above its share of gatherers, another's below
ALLOCATION_WINDOWS = 2      # ...for this many windows running
MIN_SPEND = 600             # a window must spend this much for its allocation to be judged
GOLD_WARNING_S = 300        # the base's gold projected to run out this soon
UNASSIGNED_SHARE = 0.2
BANKED = 600


def _gathered_mid(row: dict) -> float:
    """The middle of the estimate for what villagers and fishing ships gathered in a window (trade left out)."""
    return sum(v for s, v in row['source_income_mid'].items() if s != 'trade')


def _by_resource(c: Counter) -> Counter:
    out = Counter()
    for s, v in c.items():
        out['Gold' if s == 'trade' else RESOURCE_OF[s]] += v
    return out


def _round(c: Counter) -> dict:
    return {r: round(c[r]) for r in RESOURCES}


def economy_windows(g: Gathering, window_s: int = WINDOW_S) -> list[dict]:
    samples, spent = g.samples(), g.spending()
    start = g.starting_resources()
    n = max(int(g.end // window_s) + (g.end % window_s > 0), 1)
    rows, bank_lo, bank_hi = [], Counter(start), Counter(start)
    for w in range(n):
        a, b = w * window_s, min((w + 1) * window_s, g.end)
        ss = [s for s in samples if a <= s['t'] < b]
        lo = _by_resource(sum((s['lo'] for s in ss), Counter()))
        hi = _by_resource(sum((s['hi'] for s in ss), Counter()))
        rally_lo = _by_resource(sum((s['rally_lo'] for s in ss), Counter()))
        rally_hi = _by_resource(sum((s['rally_hi'] for s in ss), Counter()))
        cost = Counter()
        for t, c in spent:
            if a <= t < b:
                cost.update(c)
        # what was spent was gathered: a shortfall even at the high bound was gathered by villagers the orders miss
        unseen = Counter()
        for r in RESOURCES:
            bank_lo[r] += lo[r] - cost[r]
            bank_hi[r] += hi[r] - cost[r]
            if bank_hi[r] < 0:
                unseen[r] = -bank_hi[r]
                bank_lo[r], bank_hi[r] = max(bank_lo[r] + unseen[r], 0), 0
        # reconcile: if spending forced unseen non-gold income, offset double-counted rally income on other resources
        # (gold shortfalls often come from caravans, tech dwarves or mines without explicit clicks, not misrouted rallies)
        if unseen:
            for r, added in unseen.items():
                if r == 'Gold':
                    continue
                others = [o for o in RESOURCES if o != r and not unseen[o]]
                tot_lo = sum(min(rally_lo[o], max(bank_lo[o], 0)) for o in others)
                tot_hi = sum(min(rally_hi[o], max(bank_hi[o], 0)) for o in others)
                if tot_lo > 0:
                    take = min(added, tot_lo)
                    for o in others:
                        avail = min(rally_lo[o], max(bank_lo[o], 0))
                        cut = take * avail / tot_lo
                        lo[o] -= cut
                        bank_lo[o] -= cut
                        rally_lo[o] -= cut
                if tot_hi > 0:
                    take = min(added, tot_hi)
                    for o in others:
                        avail = min(rally_hi[o], max(bank_hi[o], 0))
                        cut = take * avail / tot_hi
                        hi[o] -= cut
                        bank_hi[o] -= cut
                        rally_hi[o] -= cut
        lo, hi = lo + unseen, hi + unseen
        mid = ss[len(ss) // 2] if ss else None
        tasks = mid['tasks'] if mid else Counter()
        rows.append({'window': f'{fmt_time(a)}-{fmt_time(b)}', 'start_s': a, 'end_s': b, 'unseen_income': unseen,
                     'villagers': dict(sorted(tasks.items(), key=lambda x: -x[1])),
                     'fishing_ships': mid['fishing'] if mid else 0,
                     'standing_farms': mid.get('standing_farms', 0) if mid else 0,
                     'caravans_trading': mid['caravans'] if mid else 0,
                     'at_risk': mid['at_risk'] if mid else 0,
                     'civilians': mid['civilians'] if mid else 0,
                     'source_income_mid': {s: round((sum(x['lo'][s] for x in ss) + sum(x['hi'][s] for x in ss)) / 2)
                                           for s in INCOME_SOURCES if any(x['hi'][s] for x in ss)},
                     'income_lo': lo, 'income_hi': hi, 'spent': cost,
                     'bank_lo': Counter(bank_lo), 'bank_hi': Counter(bank_hi)})
    return rows


_windows = economy_windows


def _gatherer_shares(row: dict) -> dict[str, float]:
    by = Counter({'Food': row['fishing_ships']})
    for s, n in row['villagers'].items():
        if s in RESOURCE_OF:
            by[RESOURCE_OF[s]] += n
    total = sum(by.values())
    return {r: by[r] / total for r in RESOURCES} if total else {}


def _stretches(hits: list[tuple[dict, str, dict]]) -> list[dict]:
    """(row, key, details) for flagged windows -> one entry per run of windows in a row with the same key; the details
    of the run's biggest window are kept (by its first value)."""
    out, last = [], {}
    for row, key, details in hits:
        run = last.get(key)
        if run and run['end_s'] == row['start_s']:
            run['end_s'] = row['end_s']
            run['entry']['windows'] = f"{run['entry']['windows'].split('-')[0]}-{row['window'].split('-')[1]}"
            cost = run['entry'].get('cost_est', 0) + details.get('cost_est', 0)  # a cost adds up over the run
            if next(iter(details.values())) > next(iter(run['peak'].values())):
                run['peak'] = details
                run['entry'].update(details)
            if 'cost_est' in details:
                run['entry']['cost_est'] = cost
        else:
            entry = {'windows': row['window'], **details}
            last[key] = {'end_s': row['end_s'], 'peak': details, 'entry': entry}
            out.append(entry)
    return out


def _pools(g: Gathering, rows: list[dict]) -> list[dict]:
    """Gold, hunt, berries and herds nearest the player's base, how much the estimate gathered and when it runs out."""
    gm = game_map_for(g.replay)
    total = Counter()
    for e in g.replay.world:
        if e.id in g.resources and (src := g.resources[e.id][0]) in POOLED:
            if gm.nearest_home((e.x, e.z))[0] == g.player.id or (src == 'herd' and e.owner == g.player.id):
                total[src] += g.resources[e.id][2]
    out = []
    for src in POOLED:
        if not total[src]:
            continue
        got, empty_at = 0.0, None
        for row in rows:
            got += row['source_income_mid'].get(src, 0)
            if empty_at is None and got >= total[src]:
                empty_at = row['window']
        out.append({'resource': src, 'near': f"{g.player.name}'s base", 'amount': round(total[src]),
                    'gathered_est': round(got), 'runs_out_est': f'in the {empty_at} min window' if empty_at else None})
    return out


def _food_switch(g: Gathering, rows: list[dict]) -> dict | None:
    """When farms became the main food source, and the wood the farms took then."""
    farm = g.data.find(f'Farm{g.culture}') or g.data.find('Farm')
    attacks = [att for att in attacks_on(g.bf, g.player.team)
               if att['site_obj'].owner == g.player.id and att['value'] >= 10]
    for i, row in enumerate(rows):
        v = row['villagers']
        food = sum(v.get(s, 0) for s in ('farm', 'hunt', 'herd', 'berries'))
        if food >= 5 and v.get('farm', 0) >= food / 2:
            a = rows[max(i - 1, 0)]['start_s']
            spots = set()
            farms = 0
            for c in g.replay.commands_for(g.player.id):
                if c.type == T.BUILD and a <= c.seconds < row['end_s'] \
                        and (p := g.data.proto(c.proto_id)) and 'AbstractFarm' in p.unittypes:
                    if any(att['t'] <= c.seconds <= att['t_end'] for att in attacks):
                        continue
                    if c.points:
                        spot = (round(c.points[0][0]), round(c.points[0][2]))
                        if spot in spots:
                            continue
                        spots.add(spot)
                    farms += 1
            if not farms:
                continue
            wood = sum((rows[j]['income_lo']['Wood'] + rows[j]['income_hi']['Wood']) / 2 for j in range(max(i - 1, 0), i + 1))
            cost = farms * (farm.cost.get('Wood', 0) if farm else 0)
            return {'window': row['window'], 'farms_ordered': farms, 'farm_wood': round(cost), 'wood_gathered_est': round(wood),
                    'squeeze': cost > wood}
    return None


def _flags(g: Gathering, rows: list[dict], pools: list[dict], switch: dict | None) -> dict:
    flags = {'allocation_vs_spending': [], 'gold_running_out': None, 'farm_switch_squeeze': None}
    run, idle, banked = [], [], []
    for row in rows:
        share, spend = _gatherer_shares(row), row['spent']
        total = sum(max(spend[r], 0) for r in RESOURCES)
        pair = None
        if share and total >= MIN_SPEND:
            gap = {r: max(spend[r], 0) / total - share[r] for r in RESOURCES}
            over, under = max(gap, key=gap.get), min(gap, key=gap.get)
            # spending the orders cannot explain had gatherers the orders miss, and caravans bring gold without
            # gatherers, so the share says nothing there
            if gap[over] >= ALLOCATION_GAP and gap[under] <= -ALLOCATION_GAP and not row['unseen_income'][over] \
                    and not (over == 'Gold' and row['caravans_trading']):
                pair = (over, under, gap[over])
        run = run + [row] if pair and run and run[-1]['pair'][:2] == pair[:2] else [row] if pair else []
        row['pair'] = pair
        if len(run) == ALLOCATION_WINDOWS:
            over, under, gap_over = pair
            villagers = sum(n for s, n in row['villagers'].items() if s in RESOURCE_OF)
            flags['allocation_vs_spending'].append({
                'windows': f"{run[0]['window'].split('-')[0]}-{row['window'].split('-')[1]}",
                'spent_more_on': over, 'gathered_more': under,
                'gatherer_share': {r: f'{share[r]:.0%}' for r in RESOURCES},
                'spending_share': {r: f'{max(spend[r], 0) / total:.0%}' for r in RESOURCES},
                'suggestion': f'move about {max(round(gap_over * villagers), 1)} villagers from {under.lower()} to '
                              f'{over.lower()}' + (f', or spend the banked {under.lower()}'
                                                   if row['bank_lo'][under] >= BANKED else '')})
            run = []
        unassigned = row['villagers'].get('unassigned', 0)
        alive = sum(n for s, n in row['villagers'].items() if s not in ('no_orders_seen', 'likely_dead'))
        if alive >= 10 and unassigned / alive > UNASSIGNED_SHARE:
            gatherers = sum(n for s, n in row['villagers'].items() if s in RESOURCE_OF) + row['fishing_ships']
            per_gatherer = _gathered_mid(row) / gatherers if gatherers else 0
            idle.append((row, 'idle', {'unassigned_most': unassigned, 'of_villagers': alive,
                                       'cost_est': int(round(unassigned * per_gatherer, -1))}))
        for r in RESOURCES:
            if row['bank_lo'][r] >= BANKED and row['end_s'] - row['start_s'] >= WINDOW_S / 2:
                banked.append((row, r, {'at_least_most': round(row['bank_lo'][r], -1), 'resource': r}))
    flags['unassigned_villagers'] = _stretches(idle)
    flags['banked_resources'] = _stretches(banked)
    for entry in flags['banked_resources']:
        entry['cost_est'] = int(entry['at_least_most'])
    gold = next((p for p in pools if p['resource'] == 'gold'), None)
    if gold:
        got = 0.0
        for row in rows:
            got += row['source_income_mid'].get('gold', 0)
            rate = row['source_income_mid'].get('gold', 0) / max(row['end_s'] - row['start_s'], 1)
            left = gold['amount'] - got
            if rate and left / rate <= GOLD_WARNING_S:
                flags['gold_running_out'] = {'from_window': row['window'],
                                             'gold_left_near_base_est': max(round(left, -1), 0),
                                             'at_current_rate_lasts': f'{max(left, 0) / rate / 60:.0f} min'}
                flags['gold_without_trade'] = gold_without_trade(g.trade, row['start_s'])
                break
    flags['trade_route_cut'] = g.trade.route_cuts()
    fishing = max((row['fishing_ships'] for row in rows), default=0)
    food_left = [p for p in pools if p['resource'] in ('hunt', 'berries') and p['runs_out_est'] and fishing < 5]
    if switch and switch['squeeze']:
        flags['farm_switch_squeeze'] = {**switch, 'note': 'the farms cost more wood than the wood villagers brought in then'}
    elif food_left and not switch:
        flags['farm_switch_squeeze'] = {'note': 'hunt or berries near the base ran out with most food villagers not farming',
                                        'pools': [p['resource'] for p in food_left]}
    return {k: v for k, v in flags.items() if v}


def economy_review(replay: Replay, player, g: Gathering | None = None) -> dict:
    g = g or Gathering(replay, player)
    rows = g.rows
    pools = _pools(g, rows)
    switch = _food_switch(g, rows)
    timeline = []
    for row in rows:
        timeline.append({
            'window': row['window'], 'villagers': row['villagers'], 'fishing_ships': row['fishing_ships'],
            **({'standing_farms': row['standing_farms']} if row.get('standing_farms') else {}),
            **({'caravans_trading': row['caravans_trading']} if row['caravans_trading'] else {}),
            'villagers_at_risk': row['at_risk'], 'civilians_est': row['civilians'],
            'income_est': {r: f"{round(min(row['income_lo'][r], row['income_hi'][r]), -1):.0f}-{round(max(row['income_lo'][r], row['income_hi'][r]), -1):.0f}" for r in RESOURCES},
            **({'of_which_inferred_from_spending': {r: round(v, -1) for r, v in row['unseen_income'].items()}}
               if row['unseen_income'] else {}),
            'spent': _round(row['spent']),
            'bank_est': {r: f"{round(row['bank_lo'][r], -1):.0f} to {round(row['bank_hi'][r], -1):.0f}" for r in RESOURCES}})
    lo = sum((r['income_lo'] for r in rows), Counter())
    hi = sum((r['income_hi'] for r in rows), Counter())
    return {'player': player.name, 'god': player.civ,
            'villager_cap': round(g.cap), 'villagers_held_at_cap': g.held_at_cap,
            'villager_deaths_seen': len(g.deaths_seen),
            **({'villager_deaths_from_aomstats': len(g.deaths_unseen)} if g.deaths_unseen else {}),
            'gathered_total_est': {r: f'{round(lo[r], -2):.0f}-{round(hi[r], -2):.0f}' for r in RESOURCES},
            'timeline': timeline, 'resource_pools_near_base': pools, 'food_switch_to_farms': switch,
            'flags': _flags(g, rows, pools, switch), 'assumptions': ASSUMPTIONS}
