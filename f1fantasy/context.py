"""Контекст уик-энда: практики, погода, история трассы, новости."""

from __future__ import annotations

import html
import re
import statistics
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from .fantasy import Gameday
from .http import FetchError, fetch_json, fetch_text

JOLPICA = "https://api.jolpi.ca/ergast/f1"
F1_SITE = "https://www.formula1.com"


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


# ---------------------------------------------------------------- трасса (Jolpica)


@dataclass
class CircuitInfo:
    circuit_id: str
    name: str
    lat: float
    lon: float
    round: int
    race_date: date


def find_circuit(gd: Gameday, offline: bool = False) -> CircuitInfo | None:
    data = fetch_json(f"{JOLPICA}/{gd.season}.json?limit=100", ttl=24 * 3600, offline=offline)
    races = data["MRData"]["RaceTable"]["Races"]
    deadline = gd.deadline.date() if gd.deadline else None
    best = None
    for r in races:
        rd = date.fromisoformat(r["date"])
        score = None
        if r["raceName"].lower() == gd.meeting_name.lower():
            score = 0
        elif deadline is not None and abs((rd - deadline).days) <= 3:
            score = 1
        if score is not None and (best is None or score < best[0]):
            best = (score, r, rd)
    if best is None:
        return None
    _, r, rd = best
    loc = r["Circuit"]["Location"]
    return CircuitInfo(
        circuit_id=r["Circuit"]["circuitId"],
        name=r["Circuit"]["circuitName"],
        lat=float(loc["lat"]),
        lon=float(loc["long"]),
        round=int(r["round"]),
        race_date=rd,
    )


def _season_results(year: int, offline: bool) -> list[dict]:
    """Все результаты гонок сезона (постранично, лимит API = 100)."""
    out, offset = [], 0
    ttl = None if year < date.today().year else 24 * 3600
    while True:
        d = fetch_json(f"{JOLPICA}/{year}/results.json?limit=100&offset={offset}", ttl=ttl, offline=offline)
        mr = d["MRData"]
        for race in mr["RaceTable"]["Races"]:
            for res in race["Results"]:
                out.append({"round": int(race["round"]), "circuit": race["Circuit"]["circuitId"], **res})
        offset += int(mr["limit"])
        if offset >= int(mr["total"]):
            break
        if not offline:
            time.sleep(0.3)  # бережём лимиты Jolpica
    return out


def _is_classified(res: dict) -> bool:
    return res.get("positionText", "").isdigit()


def track_affinity(circuit_id: str, season: int, editions: int = 3, offline: bool = False) -> dict[str, dict]:
    """Насколько гонщик на этой трассе финиширует лучше/хуже своего обычного уровня.

    Возвращает {TLA: {"delta": среднее (место на трассе - медианное место в сезоне), "n": число гонок}}.
    Отрицательная delta = на этой трассе гонщик обычно выше своего среднего.
    """
    data = fetch_json(f"{JOLPICA}/circuits/{circuit_id}/races.json?limit=100", ttl=7 * 24 * 3600, offline=offline)
    years = sorted({int(r["season"]) for r in data["MRData"]["RaceTable"]["Races"] if int(r["season"]) < season})
    years = years[-editions:]
    acc: dict[str, list[tuple[float, float]]] = {}
    for i, y in enumerate(years):
        try:
            results = _season_results(y, offline)
        except FetchError:
            continue
        by_driver: dict[str, list[int]] = {}
        at_track: dict[str, int] = {}
        for res in results:
            code = (res["Driver"].get("code") or res["Driver"]["familyName"][:3]).upper()
            if not _is_classified(res):
                continue
            pos = int(res["position"])
            by_driver.setdefault(code, []).append(pos)
            if res["circuit"] == circuit_id:
                at_track[code] = pos
        weight = 1.0 + i * 0.5  # свежие сезоны весомее
        for code, pos in at_track.items():
            seasonal = by_driver.get(code) or [pos]
            if len(seasonal) < 4:
                continue
            acc.setdefault(code, []).append((pos - statistics.median(seasonal), weight))
    out = {}
    for code, vals in acc.items():
        wsum = sum(w for _, w in vals)
        out[code] = {"delta": sum(d * w for d, w in vals) / wsum, "n": len(vals)}
    return out


# ---------------------------------------------------------------- погода (Open-Meteo)


@dataclass
class DayWeather:
    day: date
    rain_prob: float
    temp_max: float
    wind_max: float


def weather_forecast(lat: float, lon: float, days: list[date], offline: bool = False) -> dict[date, DayWeather]:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat:.3f}&longitude={lon:.3f}"
        "&daily=precipitation_probability_max,temperature_2m_max,wind_speed_10m_max"
        "&timezone=auto&forecast_days=16"
    )
    d = fetch_json(url, ttl=3 * 3600, offline=offline)["daily"]
    out = {}
    for i, t in enumerate(d["time"]):
        dd = date.fromisoformat(t)
        if dd in days:
            out[dd] = DayWeather(
                day=dd,
                rain_prob=float(d["precipitation_probability_max"][i] or 0),
                temp_max=float(d["temperature_2m_max"][i] or 0),
                wind_max=float(d["wind_speed_10m_max"][i] or 0),
            )
    return out


# ---------------------------------------------------------------- практики (formula1.com)


@dataclass
class PracticeSession:
    name: str
    # TLA -> (позиция, отставание от лучшего в %, кругов)
    results: dict[str, tuple[int, float | None, int]] = field(default_factory=dict)


def _parse_laptime(s: str) -> float | None:
    s = s.strip()
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    return int(m.group(1) or 0) * 60 + float(m.group(2))


def parse_results_table(page: str) -> list[list[str]]:
    i = page.find("<table")
    if i < 0:
        return []
    tb = page[i : page.find("</table>", i)]
    rows = []
    for r in re.findall(r"<tr.*?</tr>", tb, re.S):
        cells = [re.sub(r"<[^>]+>", " ", c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)]
        rows.append([html.unescape(" ".join(c.split())) for c in cells])
    return rows


def parse_practice(page: str, name: str) -> PracticeSession:
    rows = parse_results_table(page)
    sess = PracticeSession(name)
    if not rows:
        return sess
    header = [h.lower() for h in rows[0]]
    try:
        i_pos = header.index("pos.")
        i_drv = header.index("driver")
        i_time = next(i for i, h in enumerate(header) if "time" in h)
        i_laps = header.index("laps")
    except (ValueError, StopIteration):
        return sess
    best = None
    for r in rows[1:]:
        if len(r) <= max(i_pos, i_drv, i_time, i_laps) or not r[i_pos].isdigit():
            continue
        code = r[i_drv].split()[-1].upper()
        t = r[i_time]
        gap_s = None
        if t.startswith("+"):
            gap_s = _parse_laptime(t.lstrip("+").rstrip("s"))
        else:
            lt = _parse_laptime(t)
            if lt is not None:
                best = lt
                gap_s = 0.0
        gap_pct = (gap_s / best * 100) if (gap_s is not None and best) else None
        laps = int(r[i_laps]) if r[i_laps].isdigit() else 0
        sess.results[code] = (int(r[i_pos]), gap_pct, laps)
    return sess


def find_meeting_path(gd: Gameday, offline: bool = False) -> str | None:
    page = fetch_text(f"{F1_SITE}/en/results/{gd.season}/races", ttl=24 * 3600, offline=offline)
    links = dict.fromkeys(re.findall(rf"/en/results/{gd.season}/races/(\d+)/([a-z0-9-]+)/race-result", page))
    candidates = [slugify(x) for x in (gd.circuit_location, gd.meeting_location, gd.country) if x]
    for cand in candidates:
        for mid, slug in links:
            if slug == cand:
                return f"/en/results/{gd.season}/races/{mid}/{slug}"
    for cand in candidates:
        for mid, slug in links:
            if cand in slug or slug in cand:
                return f"/en/results/{gd.season}/races/{mid}/{slug}"
    return None


def practice_sessions(gd: Gameday, offline: bool = False) -> list[PracticeSession]:
    path = find_meeting_path(gd, offline)
    if not path:
        return []
    out = []
    for n in (1, 2, 3):
        try:
            page = fetch_text(f"{F1_SITE}{path}/practice/{n}", ttl=20 * 60, offline=offline)
        except FetchError:
            continue
        s = parse_practice(page, f"FP{n}")
        if len(s.results) >= 10:
            out.append(s)
    return out


# ---------------------------------------------------------------- новости (RSS formula1.com)

NEWS_FLAGS = {
    "штраф": ["penalt", "grid drop", "back of the grid", "pit lane start", "pitlane start"],
    "замена/здоровье": ["replace", "stand-in", "reserve driver", "ill", "unwell", "injur", "withdraw", "ruled out"],
    "авария/поломка": ["crash", "damage", "spin", "red flag", "failure", "gearbox", "power unit", "engine", "issue"],
    "обновления": ["upgrade", "new floor", "new parts", "update package"],
    "темп+": ["fastest", "sweep", "top", "lead", "quickest", "step", "dominant"],
    "темп-": ["struggl", "deficit", "tricky", "searching", "worried", "slow", "balance"],
}


@dataclass
class NewsItem:
    title: str
    description: str
    link: str
    tags: list[str]
    mentions: list[str]


def fetch_news(names: dict[str, list[str]], offline: bool = False) -> list[NewsItem]:
    """names: код игрока -> варианты имени для поиска в тексте."""
    text = fetch_text(f"{F1_SITE}/en/latest/all.xml", ttl=20 * 60, offline=offline)
    root = ET.fromstring(text.strip())
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        link = (item.findtext("link") or "").strip()
        blob = f"{title} {desc}"
        low = blob.lower()
        tags = [tag for tag, kws in NEWS_FLAGS.items() if any(re.search(rf"\b{re.escape(k)}", low) for k in kws)]
        mentions = [code for code, variants in names.items() if any(re.search(rf"\b{re.escape(v)}\b", blob) for v in variants)]
        out.append(NewsItem(title, desc, link, tags, mentions))
    return out


def session_days(gd: Gameday) -> list[date]:
    return sorted({d.date() for _, d in gd.sessions})


__all__ = [
    "CircuitInfo",
    "DayWeather",
    "NewsItem",
    "PracticeSession",
    "fetch_news",
    "find_circuit",
    "parse_practice",
    "practice_sessions",
    "session_days",
    "track_affinity",
    "weather_forecast",
]

