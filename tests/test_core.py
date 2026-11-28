import itertools
from datetime import datetime, timezone

import pytest

from f1fantasy.context import parse_practice
from f1fantasy.fantasy import Gameday, Player, SessionPoints, parse_players, parse_schedule, parse_session_points
from f1fantasy.model import ModelConfig, Override, Projection, practice_ranks, project
from f1fantasy.optimizer import Rules, optimize


def _raw(pid, code, kind="DRIVER", team="1", price=10.0, active="1", sessions=None):
    return {
        "PlayerId": pid,
        "PositionName": kind,
        "Value": price,
        "OldPlayerValue": price,
        "TeamId": team,
        "FUllName": code.title(),
        "DisplayName": code,
        "TeamName": "T" + team,
        "IsActive": active,
        "DriverTLA": code,
        "OverallPpints": "0",
        "SelectedPercentage": "10",
        "SessionWisePoints": sessions or [],
        "AdditionalStats": {"value_for_money": 1.0},
    }


def test_parse_session_points_splits_sprint_and_no_negative():
    raw = _raw(
        "1",
        "AAA",
        sessions=[
            {"sessiontype": "Sprint Qualifying", "points": -1, "nonegative_points": 9},
            {"sessiontype": "Qualifying", "points": 10, "nonegative_points": 10},
            {"sessiontype": "Race", "points": 35, "nonegative_points": 40},
        ],
    )
    sp = parse_session_points(raw)
    assert sp.sprint == -1 and sp.quali == 10 and sp.race == 35
    assert sp.total == 44 and sp.nn_total == 59
    assert sp.is_sprint_weekend


def test_parse_session_points_none_when_no_data():
    assert parse_session_points(_raw("1", "AAA", sessions=[{"sessiontype": "Race", "points": None}])) is None


def test_parse_players_kinds_and_activity():
    feed = {"Data": {"Value": [_raw("1", "VER"), _raw("28", "MER", kind="CONSTRUCTOR", price=30), _raw("3", "OLD", active="0")]}}
    ps = parse_players(feed)
    assert [p.kind for p in ps] == ["driver", "constructor", "driver"]
    assert ps[1].price == 30 and not ps[2].active


def test_parse_schedule_groups_sessions_and_detects_sprint():
    rows = []
    for gid, stype, locked in [(1, "Qualifying", 1), (1, "Race", 1), (2, "Sprint Qualifying", 0), (2, "Qualifying", 0), (2, "Race", 0)]:
        rows.append(
            {
                "GamedayId": gid,
                "SessionType": stype,
                "SessionStartDateISO8601": f"2026-03-0{gid}T15:00:00+03:00",
                "MeetingName": f"GP{gid}",
                "GDIsLocked": locked,
                "GDIsCurrent": 1 if gid == 2 and stype == "Sprint Qualifying" else 0,
                "MaxTeamBalance": 100,
                "SubstitutionsAllowed": 2,
                "Season": "2026",
            }
        )
    sched = parse_schedule({"Data": {"Value": rows}})
    assert [g.id for g in sched] == [1, 2]
    assert sched[0].locked and not sched[1].locked
    assert sched[1].is_sprint and not sched[0].is_sprint


PRACTICE_HTML = """
<table><thead><tr><th>Pos.</th><th>No.</th><th>Driver</th><th>Team</th><th>Time / Gap</th><th>Laps</th></tr></thead>
<tbody>
<tr><td>1</td><td>12</td><td><span>Kimi</span> <span>Antonelli</span> <span>ANT</span></td><td>Mercedes</td><td>1:22.400</td><td>14</td></tr>
<tr><td>2</td><td>63</td><td>George Russell RUS</td><td>Mercedes</td><td>+0.249s</td><td>16</td></tr>
<tr><td>3</td><td>1</td><td>Max Verstappen VER</td><td>Red Bull Racing</td><td>+0.510s</td><td>3</td></tr>
</tbody></table>
"""


def test_parse_practice_table():
    s = parse_practice(PRACTICE_HTML, "FP3")
    assert s.results["ANT"][0] == 1 and s.results["ANT"][1] == 0
    assert s.results["RUS"][0] == 2 and s.results["RUS"][1] == pytest.approx(0.249 / 82.4 * 100)
    ranks, conf = practice_ranks([s], is_sprint=False)
    assert "VER" not in ranks  # меньше 5 кругов — игнорируем
    assert conf == pytest.approx(0.4)


# ------------------------------------------------------------------ оптимизатор


def _proj(pid, kind, price, exp, std=0.0):
    p = Player(pid, pid, pid, kind, "t", "T", price, price, 0, 0, True)
    pr = Projection(p, base=exp, std=std)
    return pr


def _pool():
    import random

    rnd = random.Random(7)
    drivers = [_proj(f"D{i}", "driver", round(rnd.uniform(4, 30), 1), rnd.uniform(-3, 40)) for i in range(10)]
    cons = [_proj(f"C{i}", "constructor", round(rnd.uniform(5, 32), 1), rnd.uniform(0, 70)) for i in range(5)]
    return drivers + cons


def _brute(projs, rules, chip_mult=2):
    ds = [p for p in projs if p.player.is_driver]
    cs = [p for p in projs if not p.player.is_driver]
    best = None
    for d in itertools.combinations(ds, 5):
        for c in itertools.combinations(cs, 2):
            cost = sum(p.player.price for p in d + c)
            if cost > rules.budget + 1e-9:
                continue
            s = sorted((p.expected for p in d), reverse=True)
            val = sum(s) + sum(p.expected for p in c) + (chip_mult - 1) * s[0]
            if rules.chip == "extra-drs":
                val += s[1]
            if rules.current_team and not rules.transfers_free:
                kept = len(rules.current_team & {p.player.id for p in d + c})
                val -= max(0, 7 - kept - rules.free_transfers) * 10
            best = val if best is None else max(best, val)
    return best


@pytest.mark.parametrize("budget", [70.0, 100.0, 130.0])
def test_optimizer_matches_brute_force(budget):
    projs = _pool()
    rules = Rules(budget=budget)
    res = optimize(projs, rules, top_k=3)
    assert res[0].net == pytest.approx(_brute(projs, rules))
    assert res[0].cost <= budget + 1e-9
    assert res[0].drs is max(res[0].drivers, key=lambda p: p.expected)
    assert res[0].net >= res[1].net >= res[2].net


def test_optimizer_transfer_penalty_matches_brute_force():
    projs = _pool()
    current = {"D0", "D1", "D2", "D3", "D4", "C0", "C1"}
    rules = Rules(budget=110.0, current_team=current, free_transfers=1)
    res = optimize(projs, rules, top_k=1)[0]
    assert res.net == pytest.approx(_brute(projs, rules))
    assert res.penalty == max(0, res.transfers - 1) * 10


def test_wildcard_and_limitless_remove_penalty_and_budget():
    projs = _pool()
    current = {"D0", "D1", "D2", "D3", "D4", "C0", "C1"}
    wc = optimize(projs, Rules(budget=100.0, current_team=current, free_transfers=0, chip="wildcard"), top_k=1)[0]
    assert wc.penalty == 0
    lim = optimize(projs, Rules(budget=1.0, chip="limitless"), top_k=1)[0]
    top5 = sorted((p.expected for p in projs if p.player.is_driver), reverse=True)[:5]
    top2 = sorted((p.expected for p in projs if not p.player.is_driver), reverse=True)[:2]
    assert lim.expected == pytest.approx(sum(top5) + top5[0] + sum(top2))


def test_extra_drs_matches_brute_force():
    projs = _pool()
    rules = Rules(budget=100.0, chip="extra-drs")
    res = optimize(projs, rules, top_k=1)[0]
    assert res.net == pytest.approx(_brute(projs, rules, chip_mult=3))
    assert res.extra_drs is not None and res.extra_drs is not res.drs


def test_lock_and_exclude():
    projs = _pool()
    worst = min((p for p in projs if p.player.is_driver), key=lambda p: p.expected)
    best = max((p for p in projs if p.player.is_driver), key=lambda p: p.expected)
    res = optimize(projs, Rules(budget=200.0, locked={worst.player.id}, excluded={best.player.id}), top_k=1)[0]
    ids = res.ids
    assert worst.player.id in ids and best.player.id not in ids


# ------------------------------------------------------------------ модель


def _player_with_history(pid, kind, price, totals, team="t"):
    p = Player(pid, pid, pid, kind, team, "T", price, price, 0, 0, True)
    for g, t in enumerate(totals, start=1):
        p.history[g] = SessionPoints(quali=t * 0.3, race=t * 0.7)
    return p


def _gd(sprint=False):
    sessions = [("Qualifying", datetime(2026, 5, 1, tzinfo=timezone.utc)), ("Race", datetime(2026, 5, 2, tzinfo=timezone.utc))]
    if sprint:
        sessions.insert(0, ("Sprint Qualifying", datetime(2026, 4, 30, tzinfo=timezone.utc)))
    return Gameday(10, "GP", "", "", "", "", 2026, sessions, False, True, 100.0, 2)


def test_projection_prefers_recent_form_and_applies_overrides():
    rising = _player_with_history("UP", "driver", 10, [0, 0, 0, 0, 30, 30, 30])
    falling = _player_with_history("DOWN", "driver", 10, [30, 30, 30, 30, 0, 0, 0])
    others = [_player_with_history(f"X{i}", "driver", 10, [10] * 7) for i in range(3)]
    cons = [_player_with_history("C1", "constructor", 20, [40] * 7)]
    projs = {p.player.code: p for p in project([rising, falling, *others, *cons], _gd(), ModelConfig(form_weight=0.6))}
    assert projs["UP"].expected > projs["DOWN"].expected
    before = projs["X0"].expected
    projs2 = {p.player.code: p for p in project([rising, falling, *others, *cons], _gd(), ModelConfig(), overrides={"X0": Override(delta=-5)})}
    assert projs2["X0"].expected == pytest.approx(before - 5)


def test_newcomer_shrinks_to_price_prior():
    vets = [_player_with_history(f"V{i}", "driver", 10, [20] * 8) for i in range(4)]
    rookie = _player_with_history("NEW", "driver", 10, [0])
    projs = {p.player.code: p for p in project([*vets, rookie], _gd())}
    assert 0 < projs["NEW"].expected < 20  # подтянут к уровню цены
    assert any("мало данных" in n for n in projs["NEW"].notes)


# ------------------------------------------------------------------ веб-приложение


def test_check_init_data_accepts_valid_and_rejects_tampered():
    import hashlib
    import hmac
    import json
    import time
    import urllib.parse

    from f1fantasy.app import check_init_data

    token = "123:ABC"
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": 42, "first_name": "Test"})}
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    good = urllib.parse.urlencode(fields)
    assert check_init_data(good, token)["id"] == 42
    assert check_init_data(good.replace("Test", "Evil"), token) is None
    assert check_init_data(good, "999:OTHER") is None
