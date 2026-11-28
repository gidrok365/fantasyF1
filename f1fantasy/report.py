"""Текстовый отчёт (Markdown — читается и в терминале)."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import zip_longest

from .context import DayWeather, NewsItem, PracticeSession
from .fantasy import Gameday
from .model import Projection
from .optimizer import Lineup, Rules


@dataclass
class ReportData:
    gameday: Gameday
    rules: Rules
    projections: list[Projection]
    lineups: list[Lineup]
    current: Lineup | None = None
    weather: dict = field(default_factory=dict)
    practice: list[PracticeSession] = field(default_factory=list)
    news: list[NewsItem] = field(default_factory=list)
    circuit_name: str = ""
    warnings: list[str] = field(default_factory=list)


def _sign(x: float) -> str:
    return f"{x:+.1f}" if abs(x) >= 0.05 else "·"


def _table(headers: list[str], rows: list[list[str]], align: str | None = None) -> str:
    align = align or "l" * len(headers)
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]

    def fmt(cells):
        out = []
        for c, w, a in zip(cells, widths, align):
            out.append(c.rjust(w) if a == "r" else c.ljust(w))
        return "| " + " | ".join(out) + " |"

    sep = "|" + "|".join(("-" * (w + 1) + ":") if a == "r" else ("-" * (w + 2)) for w, a in zip(widths, align)) + "|"
    return "\n".join([fmt(headers), sep, *(fmt(r) for r in rows)])


def _lineup_table(lu: Lineup) -> str:
    rows = []
    for p in lu.drivers:
        mark = ""
        if p is lu.drs:
            mark = "DRS ×3" if lu.extra_drs is not None else "DRS ×2"
        elif lu.extra_drs is not None and p is lu.extra_drs:
            mark = "DRS ×2"
        rows.append(["Гонщик", f"{p.player.code} {p.player.name}", p.player.team_name, f"{p.player.price:.1f}", f"{p.expected:.1f}", mark])
    for p in lu.constructors:
        rows.append(["Конструктор", p.player.name, "", f"{p.player.price:.1f}", f"{p.expected:.1f}", ""])
    return _table(["Роль", "Игрок", "Команда", "Цена, $M", "Прогноз", "Буст"], rows, "lllrrl")


def render(d: ReportData) -> str:
    g, r = d.gameday, d.rules
    out: list[str] = []
    title = f"# F1 Fantasy — {g.meeting_name} (этап {g.id})"
    out.append(title)
    meta = []
    if d.circuit_name:
        meta.append(f"Трасса: {d.circuit_name}")
    if g.deadline:
        meta.append(f"Дедлайн (начало {'спринт-квалификации' if g.is_sprint else 'квалификации'}): {g.deadline:%d.%m %H:%M} (местное, UTC{g.deadline:%z})")
    meta.append("Формат: спринт-уик-энд" if g.is_sprint else "Формат: обычный уик-энд")
    meta.append(f"Бюджет: {'без лимита (Limitless)' if r.budget_unlimited else f'{r.budget:.1f} $M'}")
    if r.chip != "none":
        meta.append(f"Чип: {r.chip}")
    out.append("\n".join(f"- {m}" for m in meta))

    for w in d.warnings:
        out.append(f"> ⚠ {w}")

    # ------------------------------------------------ контекст
    out.append("## Контекст уик-энда")
    if d.weather:
        rows = [[f"{w.day:%d.%m}", f"{w.rain_prob:.0f}%", f"{w.temp_max:.0f}°C", f"{w.wind_max:.0f} км/ч"] for w in sorted(d.weather.values(), key=lambda x: x.day) if isinstance(w, DayWeather)]
        out.append("**Погода (Open-Meteo):**\n\n" + _table(["День", "Дождь", "Темп.", "Ветер"], rows, "lrrr"))
    if d.practice:
        lines = []
        for s in d.practice:
            top = sorted(s.results.items(), key=lambda kv: kv[1][0])[:6]
            lines.append(f"- {s.name}: " + ", ".join(f"{i}. {code}" + (f" (+{gap:.2f}%)" if gap else "") for code, (i, gap, _l) in top))
        out.append("**Практики (formula1.com):**\n\n" + "\n".join(lines))
    else:
        out.append("_Результатов практик пока нет — прогноз опирается на форму и сезон._")
    relevant = [n for n in d.news if n.mentions or set(n.tags) - {"темп+", "темп-"}]
    if relevant:
        lines = []
        for n in relevant[:10]:
            tags = f" `{', '.join(n.tags)}`" if n.tags else ""
            who = f" — {', '.join(n.mentions)}" if n.mentions else ""
            lines.append(f"- {n.title}{who}{tags}")
        out.append("**Свежие новости (formula1.com) — проверьте, нужно ли внести ручные поправки:**\n\n" + "\n".join(lines))

    # ------------------------------------------------ рекомендация
    if not d.lineups:
        out.append("## Не удалось подобрать состав\nПроверьте бюджет и закреплённых игроков.")
        return "\n\n".join(out) + "\n"

    best = d.lineups[0]
    out.append("## Оптимальный состав")
    out.append(_lineup_table(best))
    summary = [f"Стоимость: **{best.cost:.1f} $M**" + ("" if r.budget_unlimited else f" (остаток {r.budget - best.cost:.1f})"), f"Ожидаемые очки: **{best.expected:.1f}**"]
    if r.current_team:
        summary.append(f"Трансферов: {best.transfers} (бесплатных {r.free_transfers}{', чип снимает лимит' if r.transfers_free else ''}), штраф: {(-best.penalty if best.penalty else 0):.0f}")
        summary.append(f"Итог с учётом штрафа: **{best.net:.1f}**")
    out.append("\n".join(f"- {s}" for s in summary))

    if d.current is not None:
        by_id = {p.player.id: p for p in d.projections}
        outs = [by_id[i] for i in r.current_team - best.ids if i in by_id]
        ins = [by_id[i] for i in best.ids - r.current_team if i in by_id]
        delta = best.net - d.current.expected
        out.append("### Трансферы")
        if not ins:
            out.append("Текущий состав уже оптимален — трансферы не нужны.")
        else:
            rows = [
                [f"{o.player.code} ({o.expected:.1f})" if o else "", f"{i.player.code} ({i.expected:.1f})" if i else ""]
                for o, i in zip_longest(outs, ins)
            ]
            out.append(_table(["Продать", "Купить"], rows))
            out.append(f"Текущий состав: {d.current.expected:.1f} оч. → новый: {best.net:.1f} оч. (**{delta:+.1f}**)")
            if delta < 3:
                out.append("_Выигрыш небольшой — можно сохранить трансферы на следующий этап._")

    if len(d.lineups) > 1:
        out.append("## Альтернативы")
        rows = []
        for i, lu in enumerate(d.lineups[1:], start=2):
            names = ", ".join(p.player.code for p in lu.drivers) + " + " + ", ".join(p.player.code for p in lu.constructors)
            rows.append([str(i), names, lu.drs.player.code, f"{lu.cost:.1f}", f"{lu.net:.1f}"])
        out.append(_table(["#", "Состав", "DRS", "Цена", "Очки"], rows, "llllr"))

    # ------------------------------------------------ прогнозы
    out.append("## Прогноз по игрокам")
    for kind, title in (("driver", "Гонщики"), ("constructor", "Конструкторы")):
        rows = []
        for p in [x for x in d.projections if x.player.kind == kind]:
            rows.append(
                [
                    p.player.code,
                    f"{p.player.price:.1f}",
                    f"{p.expected:.1f}",
                    f"{p.form:.1f}",
                    f"{p.season_avg:.1f}",
                    _sign(p.practice_adj),
                    _sign(p.track_adj),
                    _sign(p.weather_adj + p.manual_adj),
                    f"{p.points_per_million:.2f}",
                    f"{p.std:.0f}",
                    "; ".join(p.notes),
                ]
            )
        out.append(f"### {title}")
        out.append(_table(["Код", "Цена", "Прогноз", "Форма", "Сезон", "Практ.", "Трасса", "Прочее", "Оч/$M", "σ", "Заметки"], rows, "lrrrrrrrrrl"))
    out.append(
        "_Прогноз = смесь формы (экспоненциально взвешенные последние этапы) и среднего за сезон по официальным очкам F1 Fantasy, "
        "с поправками на темп в практиках, историю трассы, погоду и ваши ручные корректировки. σ — разброс очков за этап._"
    )
    return "\n\n".join(out) + "\n"

