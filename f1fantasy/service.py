"""Движок для веб-приложения и бота: кэширует контекст этапа и считает составы по запросу."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from . import context as ctx
from .fantasy import FantasyData, Gameday, Player, current_gameday
from .model import ModelConfig, Projection, project
from .optimizer import CHIPS, Lineup, Rules, evaluate_team, optimize

# Профили риска: score = прогноз − λ·σ. λ < 0 — ставка на потолок, λ > 0 — на стабильность.
PROFILES = (
    ("optimal", "Оптимальный", 0.0, "Максимум ожидаемых очков."),
    ("risky", "Рискованный", -1.5, "Ставка на потолок: игроки с большим разбросом. В среднем меньше очков, но может выстрелить."),
    ("careful", "Осторожный", 1.0, "Почти как оптимальный, но меньше провалов."),
    ("safe", "Очень консервативный", 2.0, "Самые стабильные игроки: меньше очков в среднем, минимальный разброс."),
)

# цвета команд из официального конфига F1 Fantasy
TEAM_COLORS = {
    "mercedes": "#00D7B6",
    "red bull racing": "#4781D7",
    "ferrari": "#ED1131",
    "mclaren": "#F47600",
    "aston martin": "#229971",
    "alpine": "#00A1E8",
    "williams": "#1868DB",
    "racing bulls": "#6C98FF",
    "audi": "#F50537",
    "haas f1 team": "#9C9FA2",
    "cadillac": "#909090",
}


def team_color(name: str) -> str:
    return TEAM_COLORS.get((name or "").lower(), "#8A96A3")


@dataclass
class Snapshot:
    gameday: Gameday
    players: list[Player]
    practice: list
    weather: dict
    news: list
    circuit_name: str
    warnings: list[str]
    created: float = field(default_factory=time.time)
    _projs: dict = field(default_factory=dict)

    def projections(self, no_negative: bool = False) -> list[Projection]:
        key = bool(no_negative)
        if key not in self._projs:
            cfg = ModelConfig(no_negative=no_negative)
            self._projs[key] = project(self.players, self.gameday, cfg, practice=self.practice, weather=self.weather)
        return self._projs[key]


class Engine:
    def __init__(self, ttl: float = 10 * 60, offline: bool = False):
        self.ttl = ttl
        self.offline = offline
        self._snap: Snapshot | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ данные
    def snapshot(self, force: bool = False) -> Snapshot:
        with self._lock:
            if force or self._snap is None or time.time() - self._snap.created > self.ttl:
                try:
                    self._snap = self._build()
                except Exception:
                    if self._snap is None:
                        raise
                    self._snap.created = time.time() - self.ttl + 60  # повторим через минуту
            return self._snap

    def _build(self) -> Snapshot:
        warnings: list[str] = []
        fd = FantasyData(offline=self.offline)
        schedule = fd.schedule()
        gd = current_gameday(schedule)
        players = fd.load(gd, schedule)

        def safe(label, fn, default):
            try:
                return fn()
            except Exception as e:
                warnings.append(f"{label}: данные недоступны ({e.__class__.__name__})")
                return default

        circuit = safe("трасса", lambda: ctx.find_circuit(gd, self.offline), None)
        practice = safe("практики", lambda: ctx.practice_sessions(gd, self.offline), [])
        weather = {}
        if circuit:
            weather = safe("погода", lambda: ctx.weather_forecast(circuit.lat, circuit.lon, ctx.session_days(gd), self.offline), {})
        names = {p.code: ([p.name.split()[-1]] if p.is_driver else [p.name]) for p in players if p.active}
        news = safe("новости", lambda: ctx.fetch_news(names, self.offline), [])
        return Snapshot(gd, players, practice, weather, news, circuit.name if circuit else gd.circuit_name, warnings)

    # ------------------------------------------------------------ сериализация
    @staticmethod
    def _proj_json(p: Projection, top_ids: set[str]) -> dict:
        pl = p.player
        return {
            "id": pl.id,
            "code": pl.code,
            "name": pl.name,
            "kind": pl.kind,
            "team": pl.team_name,
            "color": team_color(pl.team_name),
            "price": pl.price,
            "priceDelta": round(pl.price - pl.old_price, 1),
            "selected": pl.selected_pct,
            "expected": round(p.expected, 1),
            "form": round(p.form, 1),
            "season": round(p.season_avg, 1),
            "practice": round(p.practice_adj, 1),
            "practiceRank": round(p.practice_rank, 1) if p.practice_rank is not None else None,
            "other": round(p.track_adj + p.weather_adj + p.manual_adj, 1),
            "std": round(p.std, 1),
            "ppm": round(p.points_per_million, 2),
            "races": p.races,
            "notes": p.notes,
            "best": pl.id in top_ids,
        }

    @staticmethod
    def _lineup_json(lu: Lineup) -> dict:
        def boost(p):
            if p is lu.drs:
                return 3 if lu.extra_drs is not None else 2
            if lu.extra_drs is not None and p is lu.extra_drs:
                return 2
            return 1

        # разброс состава: σ игроков складываются как независимые, DRS умножает σ
        var = sum((boost(p) * p.std) ** 2 for p in lu.drivers) + sum(p.std**2 for p in lu.constructors)
        return {
            "std": round(var**0.5, 1),
            "drivers": [{"id": p.player.id, "boost": boost(p)} for p in lu.drivers],
            "constructors": [{"id": p.player.id} for p in lu.constructors],
            "cost": round(lu.cost, 1),
            "expected": round(lu.expected, 1),
            "transfers": lu.transfers,
            "penalty": lu.penalty,
            "net": round(lu.net, 1),
        }

    def state(self) -> dict:
        s = self.snapshot()
        gd = s.gameday
        projs = s.projections()
        top_ids = set()
        for kind in ("driver", "constructor"):
            best = max((p for p in projs if p.player.kind == kind), key=lambda p: p.expected, default=None)
            if best:
                top_ids.add(best.player.id)
        return {
            "gameday": {
                "id": gd.id,
                "name": gd.meeting_name,
                "circuit": s.circuit_name,
                "country": gd.country,
                "sprint": gd.is_sprint,
                "locked": gd.locked,
                "deadline": gd.deadline.isoformat() if gd.deadline else None,
                "sessions": [{"name": n, "start": d.isoformat()} for n, d in gd.sessions],
                "budget": gd.max_budget,
                "freeTransfers": gd.free_transfers,
            },
            "weather": [
                {"day": w.day.isoformat(), "rain": w.rain_prob, "temp": w.temp_max, "wind": w.wind_max}
                for w in sorted(s.weather.values(), key=lambda w: w.day)
            ],
            "practice": [
                {
                    "name": ps.name,
                    "results": [
                        {"code": code, "pos": pos, "gap": round(gap, 3) if gap is not None else None, "laps": laps}
                        for code, (pos, gap, laps) in sorted(ps.results.items(), key=lambda kv: kv[1][0])
                    ],
                }
                for ps in s.practice
            ],
            "news": [{"title": n.title, "text": n.description, "link": n.link, "tags": n.tags, "mentions": n.mentions} for n in s.news],
            "players": [self._proj_json(p, top_ids) for p in projs],
            "chips": list(CHIPS),
            "warnings": s.warnings,
            "updated": s.created,
        }

    def optimize(self, req: dict) -> dict:
        s = self.snapshot()
        gd = s.gameday
        chip = req.get("chip") or "none"
        if chip not in CHIPS:
            raise ValueError(f"неизвестный чип: {chip}")
        projs = s.projections(no_negative=chip == "no-negative")
        known = {p.player.id: p for p in projs}

        def ids(key):
            return {str(i) for i in (req.get(key) or []) if str(i) in known}

        team = ids("team")
        if team and (sum(known[i].player.is_driver for i in team) != 5 or len(team) != 7):
            team_valid = False
        else:
            team_valid = bool(team)
        # бюджет пользователя растёт за сезон: при известном составе он = стоимость состава + банк
        bank = float(req.get("bank") or 0)
        if req.get("budget"):
            budget = float(req["budget"])
        elif team_valid:
            budget = sum(known[i].player.price for i in team) + bank
        else:
            budget = gd.max_budget + bank
        cfg = ModelConfig(no_negative=chip == "no-negative", risk_aversion=float(req.get("risk") or 0))
        rules = Rules(
            budget=budget,
            current_team=team if team_valid else set(),
            free_transfers=int(req.get("freeTransfers", gd.free_transfers)),
            chip=chip,
            locked=ids("lock"),
            excluded=ids("exclude"),
        )
        top = max(1, min(int(req.get("top") or 5), 10))
        lineups = optimize(projs, rules, cfg, top_k=top)
        current = evaluate_team(projs, team, rules) if team_valid else None
        out = {
            "budget": round(budget, 1),
            "chip": chip,
            "lineups": [self._lineup_json(lu) for lu in lineups],
            "current": self._lineup_json(current) if current else None,
            "teamValid": team_valid,
        }
        if req.get("profiles"):
            profiles = []
            for key, name, lam, desc in PROFILES:
                pcfg = ModelConfig(no_negative=cfg.no_negative, risk_aversion=lam)
                res = optimize(projs, rules, pcfg, top_k=1)
                if res:
                    profiles.append({"key": key, "name": name, "desc": desc, "lineup": self._lineup_json(res[0])})
            out["profiles"] = profiles
        if current and lineups:
            best = lineups[0]
            out["transfers"] = {
                "out": sorted(team - best.ids),
                "in": sorted(best.ids - team),
                "gain": round(best.net - current.expected, 1),
            }
        return out
