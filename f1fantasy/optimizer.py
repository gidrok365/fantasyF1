"""Точный перебор всех допустимых составов (5 гонщиков + 2 конструктора)."""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field

from .model import ModelConfig, Projection, score

N_DRIVERS = 5
N_CONSTRUCTORS = 2
TRANSFER_PENALTY = 10.0

CHIPS = ("none", "wildcard", "limitless", "extra-drs", "no-negative", "autopilot")


@dataclass
class Rules:
    budget: float = 100.0
    current_team: set[str] = field(default_factory=set)  # id игроков
    free_transfers: int = 2
    chip: str = "none"
    locked: set[str] = field(default_factory=set)  # обязательно взять
    excluded: set[str] = field(default_factory=set)  # не брать

    @property
    def transfers_free(self) -> bool:
        return self.chip in ("wildcard", "limitless") or not self.current_team

    @property
    def budget_unlimited(self) -> bool:
        return self.chip == "limitless"


@dataclass
class Lineup:
    drivers: list[Projection]
    constructors: list[Projection]
    drs: Projection
    extra_drs: Projection | None
    cost: float
    expected: float  # очки с учётом DRS, но без штрафа за трансферы
    transfers: int
    penalty: float

    @property
    def net(self) -> float:
        return self.expected - self.penalty

    @property
    def ids(self) -> set[str]:
        return {p.player.id for p in self.drivers + self.constructors}


def _drs_bonus(sorted_scores: list[float], chip: str) -> float:
    # sorted_scores по убыванию; DRS удваивает лучшего, Extra DRS утраивает лучшего + обычный DRS второму
    if chip == "extra-drs":
        return 2 * sorted_scores[0] + sorted_scores[1]
    return sorted_scores[0]


def optimize(projs: list[Projection], rules: Rules, cfg: ModelConfig | None = None, top_k: int = 5) -> list[Lineup]:
    cfg = cfg or ModelConfig()
    drivers = [p for p in projs if p.player.is_driver and p.player.id not in rules.excluded]
    cons = [p for p in projs if not p.player.is_driver and p.player.id not in rules.excluded]
    sc = {p.player.id: score(p, cfg) for p in projs}
    price = {p.player.id: round(p.player.price * 10) for p in projs}  # десятые доли миллиона
    budget = 10**9 if rules.budget_unlimited else round(rules.budget * 10 + 1e-6)
    cur = rules.current_team

    def combos(pool, k):
        locked = [p for p in pool if p.player.id in rules.locked]
        rest = [p for p in pool if p.player.id not in rules.locked]
        if len(locked) > k:
            raise ValueError("закреплено больше игроков, чем мест в составе")
        for c in itertools.combinations(rest, k - len(locked)):
            yield tuple(locked) + c

    d_list = []
    for c in combos(drivers, N_DRIVERS):
        scores = sorted((sc[p.player.id] for p in c), reverse=True)
        total = sum(scores) + _drs_bonus(scores, rules.chip)
        d_list.append((total, sum(price[p.player.id] for p in c), sum(p.player.id in cur for p in c), c))
    d_list.sort(key=lambda x: -x[0])

    c_list = []
    for c in combos(cons, N_CONSTRUCTORS):
        c_list.append((sum(sc[p.player.id] for p in c), sum(price[p.player.id] for p in c), sum(p.player.id in cur for p in c), c))
    c_list.sort(key=lambda x: -x[0])
    if not d_list or not c_list:
        return []

    heap: list[tuple[float, int, tuple]] = []
    counter = itertools.count()
    for c_score, c_cost, c_keep, c_combo in c_list:
        if len(heap) >= top_k and c_score + d_list[0][0] <= heap[0][0]:
            break
        left = budget - c_cost
        for d_score, d_cost, d_keep, d_combo in d_list:
            upper = c_score + d_score
            if len(heap) >= top_k and upper <= heap[0][0]:
                break  # список отсортирован — дальше только хуже
            if d_cost > left:
                continue
            transfers = (N_DRIVERS + N_CONSTRUCTORS) - c_keep - d_keep if cur else 0
            penalty = 0.0 if rules.transfers_free else max(0, transfers - rules.free_transfers) * TRANSFER_PENALTY
            net = upper - penalty
            item = (net, next(counter), (d_combo, c_combo, transfers, penalty))
            if len(heap) < top_k:
                heapq.heappush(heap, item)
            elif net > heap[0][0]:
                heapq.heapreplace(heap, item)

    out = []
    for _net, _, (d_combo, c_combo, transfers, penalty) in sorted(heap, key=lambda x: (-x[0], x[1])):
        out.append(build_lineup(list(d_combo), list(c_combo), rules, transfers, penalty))
    return out


def build_lineup(drivers: list[Projection], constructors: list[Projection], rules: Rules, transfers: int = 0, penalty: float = 0.0) -> Lineup:
    ds = sorted(drivers, key=lambda p: -p.expected)
    extra = ds[1] if rules.chip == "extra-drs" else None
    expected = sum(p.expected for p in drivers + constructors)
    expected += 2 * ds[0].expected + ds[1].expected if rules.chip == "extra-drs" else ds[0].expected
    return Lineup(
        drivers=ds,
        constructors=sorted(constructors, key=lambda p: -p.expected),
        drs=ds[0],
        extra_drs=extra,
        cost=sum(p.player.price for p in drivers + constructors),
        expected=expected,
        transfers=transfers,
        penalty=penalty,
    )


def evaluate_team(projs: list[Projection], team_ids: set[str], rules: Rules) -> Lineup | None:
    by_id = {p.player.id: p for p in projs}
    members = [by_id[i] for i in team_ids if i in by_id]
    d = [p for p in members if p.player.is_driver]
    c = [p for p in members if not p.player.is_driver]
    if len(d) != N_DRIVERS or len(c) != N_CONSTRUCTORS:
        return None
    return build_lineup(d, c, rules)
