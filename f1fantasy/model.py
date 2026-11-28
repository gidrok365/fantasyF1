"""Модель прогноза фэнтези-очков на ближайший этап."""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .context import DayWeather, PracticeSession
from .fantasy import Gameday, Player, SessionPoints


@dataclass
class ModelConfig:
    form_decay: float = 0.8  # вес этапа n гонок назад = decay**n
    form_weight: float = 0.4  # доля «формы» против среднего за сезон
    prior_strength: float = 2.0  # сколько «виртуальных гонок» даёт априорная оценка по цене
    practice_weight: float = 0.8
    practice_pts_per_pos: float = 1.2
    practice_cap: float = 8.0
    track_pts_per_pos: float = 0.0  # по бэктесту 2026 история трассы не улучшает прогноз — выключено
    track_cap: float = 5.0
    rain_threshold: float = 45.0
    risk_aversion: float = 0.0  # штраф за нестабильность: score = exp - λ·σ
    no_negative: bool = False


@dataclass
class Override:
    delta: float = 0.0
    mult: float = 1.0
    note: str = ""


@dataclass
class Projection:
    player: Player
    base: float = 0.0
    form: float = 0.0
    season_avg: float = 0.0
    practice_adj: float = 0.0
    practice_rank: float | None = None
    track_adj: float = 0.0
    weather_adj: float = 0.0
    manual_adj: float = 0.0
    std: float = 0.0
    races: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def expected(self) -> float:
        return self.base + self.practice_adj + self.track_adj + self.weather_adj + self.manual_adj

    @property
    def points_per_million(self) -> float:
        return self.expected / self.player.price if self.player.price else 0.0


def _ewma(values: list[float], decay: float) -> float:
    if not values:
        return 0.0
    num = den = 0.0
    for i, v in enumerate(reversed(values)):
        w = decay**i
        num += w * v
        den += w
    return num / den


def _components(h: SessionPoints, nn: bool) -> tuple[float, float, float]:
    if nn:
        return h.nn_quali, h.nn_race, h.nn_sprint
    return h.quali, h.race, h.sprint


def base_projection(p: Player, target_is_sprint: bool, cfg: ModelConfig) -> tuple[float, float, float, float, int]:
    """(база, форма, среднее, σ, число этапов) — только из истории очков."""
    hist = [p.history[g] for g in sorted(p.history)]
    if not hist:
        return 0.0, 0.0, 0.0, 0.0, 0
    q = [_components(h, cfg.no_negative)[0] for h in hist]
    r = [_components(h, cfg.no_negative)[1] for h in hist]
    s = [_components(h, cfg.no_negative)[2] for h in hist if h.is_sprint_weekend]

    def blend(vals: list[float]) -> tuple[float, float, float]:
        f = _ewma(vals, cfg.form_decay)
        m = statistics.fmean(vals) if vals else 0.0
        return cfg.form_weight * f + (1 - cfg.form_weight) * m, f, m

    bq, fq, mq = blend(q)
    br, fr, mr = blend(r)
    base, form, avg = bq + br, fq + fr, mq + mr
    if target_is_sprint and s:
        bs, fs, ms = blend(s)
        base, form, avg = base + bs, form + fs, avg + ms
    totals = [sum(_components(h, cfg.no_negative)) for h in hist]
    std = statistics.pstdev(totals) if len(totals) > 1 else 0.0
    return base, form, avg, std, len(hist)


def practice_ranks(sessions: list[PracticeSession], is_sprint: bool) -> tuple[dict[str, float], float]:
    """Взвешенная позиция в практиках и уверенность сигнала (0..1)."""
    weights = {"FP1": 0.25, "FP2": 0.35, "FP3": 0.4}
    acc: dict[str, list[tuple[float, float]]] = {}
    conf = 0.0
    for s in sessions:
        w = weights.get(s.name, 0.3)
        conf += w
        for code, (pos, _gap, laps) in s.results.items():
            if laps < 5:  # почти не ездил — сигнал ненадёжен
                continue
            acc.setdefault(code, []).append((pos, w))
    if is_sprint:
        conf = min(1.0, conf * 2.4)  # в спринт-уик-энд есть только FP1 — это весь сигнал
    ranks = {c: sum(p * w for p, w in v) / sum(w for _, w in v) for c, v in acc.items()}
    return ranks, min(conf, 1.0)


def project(
    players: list[Player],
    target: Gameday,
    cfg: ModelConfig | None = None,
    practice: list[PracticeSession] | None = None,
    affinity: dict[str, dict] | None = None,
    weather: dict | None = None,
    overrides: dict[str, Override] | None = None,
) -> list[Projection]:
    cfg = cfg or ModelConfig()
    active = [p for p in players if p.active]
    projs = {p.id: Projection(p) for p in active}

    # 1) база из истории очков + априорная оценка по цене для новичков
    for pr in projs.values():
        pr.base, pr.form, pr.season_avg, pr.std, pr.races = base_projection(pr.player, target.is_sprint, cfg)
    for kind in ("driver", "constructor"):
        group = [pr for pr in projs.values() if pr.player.kind == kind]
        experienced = [pr for pr in group if pr.races >= 3]
        price_sum = sum(pr.player.price for pr in experienced)
        ppm = (sum(pr.base for pr in experienced) / price_sum) if price_sum else 0.0
        for pr in group:
            prior = pr.player.price * ppm
            k = cfg.prior_strength
            pr.base = (pr.races * pr.base + k * prior) / (pr.races + k)
            if pr.races < 3:
                pr.notes.append(f"мало данных ({pr.races} эт.), оценка опирается на цену")

    drivers = [pr for pr in projs.values() if pr.player.is_driver]
    constructors = [pr for pr in projs.values() if not pr.player.is_driver]
    by_code = {pr.player.code: pr for pr in drivers}

    # 2) темп в практиках этого уик-энда
    if practice:
        ranks, conf = practice_ranks(practice, target.is_sprint)
        expected_order = sorted(drivers, key=lambda pr: -pr.base)
        for i, pr in enumerate(expected_order, start=1):
            r = ranks.get(pr.player.code)
            if r is None:
                continue
            pr.practice_rank = r
            adj = (i - r) * cfg.practice_pts_per_pos * cfg.practice_weight * conf
            pr.practice_adj = max(-cfg.practice_cap, min(cfg.practice_cap, adj))

    # 3) история гонщика на этой трассе
    if affinity:
        for code, a in affinity.items():
            pr = by_code.get(code)
            if pr is None:
                continue
            adj = -a["delta"] * cfg.track_pts_per_pos * min(a["n"], 3) / 3
            pr.track_adj = max(-cfg.track_cap, min(cfg.track_cap, adj))

    # конструктор получает очки обоих гонщиков → суммируем их поправки
    for c in constructors:
        mates = [d for d in drivers if d.player.team_id == c.player.team_id]
        c.practice_adj = sum(d.practice_adj for d in mates)
        c.track_adj = sum(d.track_adj for d in mates) * 0.5

    # 4) дождь → больше хаоса, прогнозы сжимаются к среднему
    if weather:
        rain = max((w.rain_prob for w in weather.values() if isinstance(w, DayWeather)), default=0.0)
        if rain >= cfg.rain_threshold:
            chaos = min(0.3, 0.15 * (rain - cfg.rain_threshold + 15) / 40)
            for group in (drivers, constructors):
                mean = statistics.fmean(pr.base for pr in group) if group else 0.0
                for pr in group:
                    pr.weather_adj = (mean - (pr.base + pr.practice_adj + pr.track_adj)) * chaos
                    pr.std *= 1 + chaos
                    pr.notes.append(f"дождь {rain:.0f}% — повышенная непредсказуемость")

    # 5) ручные поправки пользователя (штрафы, новости, инсайды)
    for code, ov in (overrides or {}).items():
        for pr in projs.values():
            if pr.player.code == code.upper():
                before = pr.expected
                pr.manual_adj += before * (ov.mult - 1) + ov.delta
                if ov.note:
                    pr.notes.append(ov.note)

    return sorted(projs.values(), key=lambda pr: -pr.expected)


def score(pr: Projection, cfg: ModelConfig) -> float:
    """Целевая функция для оптимизатора (с учётом риска)."""
    return pr.expected - cfg.risk_aversion * pr.std
