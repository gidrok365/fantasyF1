"""Командная строка: python -m f1fantasy [опции]."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import context as ctx
from .fantasy import FantasyData, Player, current_gameday
from .model import ModelConfig, Override, project
from .optimizer import CHIPS, Rules, evaluate_team, optimize
from .report import ReportData, render


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="f1fantasy",
        description="Оптимальный состав F1 Fantasy на ближайший этап по официальным ценам и очкам.",
    )
    ap.add_argument("--gameday", type=int, help="номер этапа (по умолчанию — ближайший открытый)")
    ap.add_argument("--budget", type=float, help="лимит бюджета, $M (по умолчанию — из игры, обычно 100)")
    ap.add_argument("--team", help="текущий состав: 5 гонщиков и 2 конструктора через запятую, напр. VER,ANT,HAD,LAW,GAS,MER,RBS")
    ap.add_argument("--bank", type=float, help="свободные деньги в банке; бюджет = стоимость текущего состава + банк")
    ap.add_argument("--free-transfers", type=int, help="бесплатных трансферов (по умолчанию из игры, обычно 2)")
    ap.add_argument("--chip", choices=CHIPS, default="none", help="чип на этот этап")
    ap.add_argument("--lock", default="", help="кого обязательно взять (коды через запятую)")
    ap.add_argument("--exclude", default="", help="кого не брать (коды через запятую)")
    ap.add_argument("--overrides", type=Path, help="JSON с ручными поправками (см. overrides.example.json)")
    ap.add_argument("--top", type=int, default=5, help="сколько вариантов показать")
    ap.add_argument("--risk", type=float, default=0.0, help="неприятие риска λ: score = прогноз − λ·σ (0..0.5)")
    ap.add_argument("--form-weight", type=float, default=0.4, help="вес последней формы против среднего за сезон (0..1)")
    ap.add_argument("--practice-weight", type=float, default=0.8, help="вес темпа в практиках (0 — не учитывать)")
    ap.add_argument("--no-practice", action="store_true", help="не загружать практики")
    ap.add_argument("--no-weather", action="store_true", help="не загружать погоду")
    ap.add_argument("--track-weight", type=float, default=0.0, help="очков за позицию «любимой трассы» (0 — выкл., пробуйте 0.5–1)")
    ap.add_argument("--no-news", action="store_true", help="не загружать новости")
    ap.add_argument("--offline", action="store_true", help="работать только по кэшу")
    ap.add_argument("--report", type=Path, help="сохранить отчёт в файл (Markdown)")
    ap.add_argument("--json", type=Path, help="сохранить прогнозы и составы в JSON")
    return ap


def resolve_codes(raw: str, players: list[Player]) -> tuple[set[str], list[str]]:
    """Коды/фамилии → id игроков. Возвращает (ids, нераспознанные)."""
    ids, unknown = set(), []
    active = [p for p in players if p.active] + [p for p in players if not p.active]
    for token in filter(None, (t.strip() for t in raw.split(","))):
        t = token.upper()
        match = next((p for p in active if p.code == t or p.id == token), None)
        if match is None:
            match = next((p for p in active if t in p.name.upper()), None)
        if match is None:
            unknown.append(token)
        else:
            ids.add(match.id)
    return ids, unknown


def load_overrides(path: Path | None, players: list[Player]) -> tuple[dict[str, Override], set[str], set[str]]:
    if not path:
        return {}, set(), set()
    data = json.loads(path.read_text(encoding="utf-8"))
    ovs = {code.upper(): Override(**v) for code, v in (data.get("players") or {}).items()}
    lock, _ = resolve_codes(",".join(data.get("lock") or []), players)
    excl, _ = resolve_codes(",".join(data.get("exclude") or []), players)
    return ovs, lock, excl


def _safe(label: str, fn, warnings: list[str], default=None):
    try:
        return fn()
    except Exception as e:  # контекст — необязательный, не роняем расчёт
        warnings.append(f"{label}: не удалось получить данные ({e.__class__.__name__}: {e})")
        return default


def run(args: argparse.Namespace) -> tuple[str, ReportData]:
    warnings: list[str] = []
    fd = FantasyData(offline=args.offline)
    schedule = fd.schedule()
    gd = next((g for g in schedule if g.id == args.gameday), None) if args.gameday else current_gameday(schedule)
    if gd is None:
        raise SystemExit(f"Этап {args.gameday} не найден в расписании")
    if gd.locked:
        warnings.append("этот этап уже заблокирован в игре — прогноз носит справочный характер")

    players = fd.load(gd, schedule)
    cfg = ModelConfig(
        form_weight=args.form_weight,
        practice_weight=args.practice_weight,
        risk_aversion=args.risk,
        track_pts_per_pos=args.track_weight,
        no_negative=args.chip == "no-negative",
    )

    circuit = _safe("трасса (Jolpica)", lambda: ctx.find_circuit(gd, args.offline), warnings)
    practice = [] if args.no_practice else _safe("практики", lambda: ctx.practice_sessions(gd, args.offline), warnings, [])
    affinity = None
    if circuit and args.track_weight > 0:
        affinity = _safe("история трассы", lambda: ctx.track_affinity(circuit.circuit_id, gd.season, offline=args.offline), warnings)
    weather = {}
    if circuit and not args.no_weather:
        weather = _safe("погода", lambda: ctx.weather_forecast(circuit.lat, circuit.lon, ctx.session_days(gd), args.offline), warnings, {})
    news = []
    if not args.no_news:
        names = {}
        for p in players:
            if not p.active:
                continue
            variants = [p.name.split()[-1]] if p.is_driver else [p.name]
            names[p.code] = variants
        news = _safe("новости", lambda: ctx.fetch_news(names, args.offline), warnings, [])

    overrides, lock_ov, excl_ov = load_overrides(args.overrides, players)
    projs = project(players, gd, cfg, practice=practice, affinity=affinity, weather=weather, overrides=overrides)

    team_ids, unknown = resolve_codes(args.team or "", players)
    if unknown:
        warnings.append(f"не распознаны игроки текущего состава: {', '.join(unknown)}")
    lock, unk_l = resolve_codes(args.lock, players)
    excl, unk_e = resolve_codes(args.exclude, players)
    for u in unk_l + unk_e:
        warnings.append(f"не распознан игрок: {u}")

    price_by_id = {p.id: p.price for p in players}
    budget = args.budget or gd.max_budget
    if args.bank is not None and team_ids:
        budget = sum(price_by_id.get(i, 0) for i in team_ids) + args.bank

    rules = Rules(
        budget=budget,
        current_team=team_ids,
        free_transfers=args.free_transfers if args.free_transfers is not None else gd.free_transfers,
        chip=args.chip,
        locked=lock | lock_ov,
        excluded=excl | excl_ov,
    )
    lineups = optimize(projs, rules, cfg, top_k=args.top)
    current = evaluate_team(projs, team_ids, rules) if team_ids else None
    if team_ids and current is None:
        warnings.append("текущий состав должен содержать ровно 5 активных гонщиков и 2 конструктора")

    data = ReportData(
        gameday=gd,
        rules=rules,
        projections=projs,
        lineups=lineups,
        current=current,
        weather=weather or {},
        practice=practice or [],
        news=news or [],
        circuit_name=circuit.name if circuit else gd.circuit_name,
        warnings=warnings,
    )
    return render(data), data


def to_json(d: ReportData) -> dict:
    def pj(p):
        return {
            "id": p.player.id,
            "code": p.player.code,
            "name": p.player.name,
            "kind": p.player.kind,
            "price": p.player.price,
            "expected": round(p.expected, 2),
            "base": round(p.base, 2),
            "form": round(p.form, 2),
            "season_avg": round(p.season_avg, 2),
            "practice_adj": round(p.practice_adj, 2),
            "track_adj": round(p.track_adj, 2),
            "weather_adj": round(p.weather_adj, 2),
            "manual_adj": round(p.manual_adj, 2),
            "std": round(p.std, 2),
            "notes": p.notes,
        }

    return {
        "gameday": d.gameday.id,
        "meeting": d.gameday.meeting_name,
        "budget": d.rules.budget,
        "chip": d.rules.chip,
        "lineups": [
            {
                "drivers": [p.player.code for p in lu.drivers],
                "constructors": [p.player.code for p in lu.constructors],
                "drs": lu.drs.player.code,
                "extra_drs": lu.extra_drs.player.code if lu.extra_drs else None,
                "cost": round(lu.cost, 1),
                "expected": round(lu.expected, 2),
                "transfers": lu.transfers,
                "penalty": lu.penalty,
                "net": round(lu.net, 2),
            }
            for lu in d.lineups
        ],
        "projections": [pj(p) for p in d.projections],
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    text, data = run(args)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
        print(f"Отчёт сохранён: {args.report}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(to_json(data), ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
