"""Бэктест: прогноз на прошедшие этапы только по данным «до» и сравнение с фактом."""

from __future__ import annotations

import argparse
import statistics

from . import context as ctx
from .fantasy import BASE, FantasyData, parse_session_points
from .http import fetch_json
from .model import ModelConfig, project
from .optimizer import Rules, optimize


def _pearson(xs: list[float], ys: list[float]) -> float:
    if len(xs) < 3:
        return float("nan")
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = (sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)) ** 0.5
    return num / den if den else float("nan")


def run_backtest(
    cfg: ModelConfig,
    start: int = 5,
    end: int | None = None,
    use_practice: bool = False,
    use_track: bool = False,
    budget: float = 100.0,
    offline: bool = False,
):
    fd = FantasyData(offline=offline)
    schedule = fd.schedule()
    done = [g for g in schedule if g.locked]
    if end:
        done = [g for g in done if g.id <= end]
    rows = []
    for gd in done:
        if gd.id < start:
            continue
        players = fd.load(gd, schedule)
        raw = fetch_json(f"{BASE}/drivers/{gd.id}_en.json", ttl=None, offline=offline)["Data"]["Value"]
        actual = {}
        for r in raw:
            sp = parse_session_points(r)
            if sp is not None:
                actual[str(r["PlayerId"])] = sp.nn_total if cfg.no_negative else sp.total
        practice = []
        if use_practice:
            try:
                practice = ctx.practice_sessions(gd, offline)
            except Exception:
                practice = []
        affinity = None
        if use_track:
            try:
                circuit = ctx.find_circuit(gd, offline)
                affinity = ctx.track_affinity(circuit.circuit_id, gd.season, offline=offline) if circuit else None
            except Exception:
                affinity = None
        projs = project(players, gd, cfg, practice=practice, affinity=affinity)
        pairs = [(p.expected, actual[p.player.id]) for p in projs if p.player.id in actual and p.player.is_driver]
        mae = statistics.fmean(abs(a - b) for a, b in pairs) if pairs else float("nan")
        corr = _pearson([a for a, _ in pairs], [b for _, b in pairs])

        best = optimize(projs, Rules(budget=budget), cfg, top_k=1)
        lineup_actual = float("nan")
        if best:
            lu = best[0]
            lineup_actual = sum(actual.get(p.player.id, 0.0) for p in lu.drivers + lu.constructors) + actual.get(lu.drs.player.id, 0.0)
        rows.append((gd.id, gd.meeting_name, mae, corr, best[0].expected if best else float("nan"), lineup_actual))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="f1fantasy.backtest", description="Проверка модели на прошедших этапах сезона")
    ap.add_argument("--start", type=int, default=5)
    ap.add_argument("--end", type=int)
    ap.add_argument("--form-weight", type=float, default=0.4)
    ap.add_argument("--decay", type=float, default=0.8)
    ap.add_argument("--practice", action="store_true", help="учитывать практики (медленнее, качает страницы formula1.com)")
    ap.add_argument("--practice-weight", type=float, default=0.8)
    ap.add_argument("--track", action="store_true", help="учитывать историю трассы (Jolpica)")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args(argv)
    cfg = ModelConfig(form_weight=a.form_weight, form_decay=a.decay, practice_weight=a.practice_weight)
    rows = run_backtest(cfg, a.start, a.end, use_practice=a.practice, use_track=a.track, offline=a.offline)
    print(f"{'Этап':>4}  {'Гран-при':<32} {'MAE':>6} {'corr':>6} {'прогноз':>8} {'факт':>7}")
    for gid, name, mae, corr, exp, act in rows:
        print(f"{gid:>4}  {name[:32]:<32} {mae:6.1f} {corr:6.2f} {exp:8.1f} {act:7.1f}")
    if rows:
        print("-" * 70)
        print(
            f"Среднее: MAE {statistics.fmean(r[2] for r in rows):.2f}, corr {statistics.fmean(r[3] for r in rows):.3f}, "
            f"факт оптимального состава {statistics.fmean(r[5] for r in rows):.1f} оч./этап"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
