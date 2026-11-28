"""Официальные фиды F1 Fantasy (fantasy.formula1.com/feeds)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .http import fetch_json

BASE = "https://fantasy.formula1.com/feeds"


@dataclass
class SessionPoints:
    quali: float = 0.0
    race: float = 0.0
    sprint: float = 0.0
    # то же без отрицательных очков (для чипа No Negative)
    nn_quali: float = 0.0
    nn_race: float = 0.0
    nn_sprint: float = 0.0
    is_sprint_weekend: bool = False

    @property
    def total(self) -> float:
        return self.quali + self.race + self.sprint

    @property
    def nn_total(self) -> float:
        return self.nn_quali + self.nn_race + self.nn_sprint


@dataclass
class Player:
    id: str
    code: str  # TLA гонщика или код конструктора (MER, FER, ...)
    name: str
    kind: str  # "driver" | "constructor"
    team_id: str
    team_name: str
    price: float
    old_price: float
    season_points: float
    selected_pct: float
    active: bool
    value_for_money: float = 0.0
    # история: gameday -> очки по сессиям
    history: dict[int, SessionPoints] = field(default_factory=dict)

    @property
    def is_driver(self) -> bool:
        return self.kind == "driver"


@dataclass
class Gameday:
    id: int
    meeting_name: str
    meeting_location: str
    circuit_location: str
    country: str
    circuit_name: str
    season: int
    sessions: list[tuple[str, datetime]]
    locked: bool
    current: bool
    max_budget: float
    free_transfers: int

    @property
    def is_sprint(self) -> bool:
        return any("sprint" in s.lower() for s, _ in self.sessions)

    @property
    def deadline(self) -> datetime | None:
        return min((d for _, d in self.sessions), default=None)


def _f(x, default=0.0) -> float:
    try:
        if x in (None, ""):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def parse_session_points(raw: dict) -> SessionPoints | None:
    sessions = raw.get("SessionWisePoints") or []
    if not sessions or all(s.get("points") is None for s in sessions):
        return None
    sp = SessionPoints()
    for s in sessions:
        t = (s.get("sessiontype") or "").lower()
        p = _f(s.get("points"))
        nn = _f(s.get("nonegative_points"), p)
        if "sprint" in t:
            sp.sprint += p
            sp.nn_sprint += nn
            sp.is_sprint_weekend = True
        elif "qual" in t:
            sp.quali += p
            sp.nn_quali += nn
        else:
            sp.race += p
            sp.nn_race += nn
    return sp


def parse_players(feed: dict) -> list[Player]:
    out = []
    for r in feed["Data"]["Value"]:
        is_driver = r.get("PositionName") == "DRIVER"
        out.append(
            Player(
                id=str(r["PlayerId"]),
                code=(r.get("DriverTLA") or r.get("DisplayName") or "").upper(),
                name=r.get("FUllName") or r.get("DisplayName") or "",
                kind="driver" if is_driver else "constructor",
                team_id=str(r.get("TeamId")),
                team_name=r.get("TeamName") or (r.get("FUllName") if not is_driver else ""),
                price=_f(r.get("Value")),
                old_price=_f(r.get("OldPlayerValue")),
                season_points=_f(r.get("OverallPpints")),
                selected_pct=_f(r.get("SelectedPercentage")),
                active=str(r.get("IsActive")) == "1",
                value_for_money=_f((r.get("AdditionalStats") or {}).get("value_for_money")),
            )
        )
    return out


def _parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def parse_schedule(feed: dict) -> list[Gameday]:
    by_id: dict[int, Gameday] = {}
    for r in feed["Data"]["Value"]:
        gid = int(r["GamedayId"])
        dt = _parse_dt(r["SessionStartDateISO8601"])
        g = by_id.get(gid)
        if g is None:
            g = Gameday(
                id=gid,
                meeting_name=r.get("MeetingName", ""),
                meeting_location=r.get("MeetingLocation", ""),
                circuit_location=r.get("CircuitLocation", ""),
                country=r.get("CountryName", ""),
                circuit_name=r.get("CircuitOfficialName", ""),
                season=int(r.get("Season") or dt.year),
                sessions=[],
                locked=True,
                current=False,
                max_budget=_f(r.get("MaxTeamBalance"), 100.0),
                free_transfers=int(r.get("SubstitutionsAllowed") or 2),
            )
            by_id[gid] = g
        g.sessions.append((r.get("SessionType") or r.get("SessionName") or "", dt))
        if str(r.get("GDIsLocked")) == "0":
            g.locked = False
        if str(r.get("GDIsCurrent")) == "1":
            g.current = True
    return [by_id[k] for k in sorted(by_id)]


def current_gameday(schedule: list[Gameday]) -> Gameday:
    for g in schedule:
        if g.current and not g.locked:
            return g
    for g in schedule:
        if not g.locked:
            return g
    return schedule[-1]


class FantasyData:
    """Загрузка цен, расписания и истории очков по этапам."""

    def __init__(self, offline: bool = False):
        self.offline = offline

    def schedule(self) -> list[Gameday]:
        return parse_schedule(fetch_json(f"{BASE}/schedule/raceday_en.json", offline=self.offline))

    def players_for(self, gameday: int, final: bool = False) -> list[Player]:
        ttl = None if final else 30 * 60
        return parse_players(fetch_json(f"{BASE}/drivers/{gameday}_en.json", ttl=ttl, offline=self.offline))

    def load(self, target: Gameday, schedule: list[Gameday]) -> list[Player]:
        """Игроки с ценами на целевой этап и историей очков прошедших этапов."""
        players = self.players_for(target.id)
        by_id = {p.id: p for p in players}
        sprint_gamedays = {g.id for g in schedule if g.is_sprint}
        for g in schedule:
            if g.id >= target.id:
                break
            try:
                # последний этап может ещё корректироваться — кэшируем его ненадолго
                ttl = None if g.id < target.id - 1 else 6 * 3600
                feed_raw = fetch_json(f"{BASE}/drivers/{g.id}_en.json", ttl=ttl, offline=self.offline)
            except Exception:
                continue
            for raw in feed_raw["Data"]["Value"]:
                p = by_id.get(str(raw["PlayerId"]))
                if p is None:
                    continue
                sp = parse_session_points(raw)
                if sp is None:
                    continue
                # нулевые очки во всех сессиях = гонщик не участвовал (замена/резерв)
                if sp.quali == 0 and sp.race == 0 and sp.sprint == 0 and p.is_driver:
                    continue
                sp.is_sprint_weekend = sp.is_sprint_weekend or g.id in sprint_gamedays
                p.history[g.id] = sp
        return players
