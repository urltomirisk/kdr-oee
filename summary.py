"""Тексты «простым языком», потери в штуках и отчёт для руководителя (чистые функции, без Streamlit)."""
from __future__ import annotations

import html
from datetime import datetime
from typing import Dict, Optional

import pandas as pd

from config import LOCAL_TZ
from oee_calc import OEEResult

NB = " "
STATUS_TEXT = {
    "confirmed": "подтверждено",
    "corrected": "выбрано вручную",
    "ai": "предложено ИИ, ждёт подтверждения",
    "clarify": "нужно решение сотрудника",
    "no_signal": "нет данных",
}
OEE_REFERENCE = 0.85   # общепринятый ориентир «мирового уровня» OEE, только для справки


def fmt_int(x) -> str:
    return "—" if x is None else f"{x:,.0f}".replace(",", NB)


def fmt_pct(x: Optional[float], digits: int = 1) -> str:
    return "—" if x is None else f"{x * 100:.{digits}f}".replace(".", ",") + NB + "%"


def fmt_min(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:.0f}{NB}мин"


def fmt_num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def pieces_losses(res: OEEResult) -> Optional[Dict[str, float]]:
    """Куда «ушли» изделия относительно теоретического максимума (шт).
    теоретический максимум − остановки − замедление − брак = годные."""
    if not res.is_complete:
        return None
    k = 60.0 / res.ideal_s_per_piece        # изделий в минуту «идеальной» работы
    return {
        "theoretical": res.theoretical_max,
        "stops": res.loss_stops_min * k,
        "speed": res.loss_speed_min * k,
        "quality": float(res.rejected),
        "good": float(res.good),
    }


def verdict(res: OEEResult) -> str:
    """Короткий вывод для мастера: выполнен ли план и главная причина потерь."""
    if res.good is None:
        return "Данных о выпуске нет — оценить выполнение плана нельзя."
    if res.shortfall and res.shortfall > 0:
        head = (f"План не выполнен: принято {fmt_int(res.good)} годных из {fmt_int(res.target_good)}, "
                f"не хватило {fmt_int(res.shortfall)} шт.")
    else:
        head = (f"План выполнен: принято {fmt_int(res.good)} годных при плане {fmt_int(res.target_good)}.")
    loss = pieces_losses(res)
    if loss is None:
        return head + f" Связь со станком терялась на {fmt_min(res.unknown_min)}, поэтому OEE не рассчитан."
    names = {"stops": f"остановки ({fmt_min(res.stop_min)})",
             "speed": "более медленная работа, чем по норме",
             "quality": "брак"}
    main = max(("stops", "speed", "quality"), key=lambda k: loss[k])
    return head + f" Больше всего изделий потеряно из-за: {names[main]} — около {fmt_int(loss[main])} шт."


def plan_completion(res: OEEResult) -> Optional[float]:
    if res.good is None or not res.target_good:
        return None
    return res.good / res.target_good


def reasons_sentence(reasons: pd.DataFrame) -> str:
    parts = [f"{r.category} — {fmt_min(r.minutes)}" for r in reasons.itertuples() if r.minutes > 0]
    return "; ".join(parts) if parts else "остановок нет"


def _author_text(name: str, ts: str) -> str:
    if not name:
        return "—"
    parts = name.split()
    short = f"{parts[0]} {parts[1][0]}." if len(parts) >= 2 else name
    when = ""
    if ts:
        try:
            when = f", {datetime.fromisoformat(ts):%d.%m %H:%M}"
        except ValueError:
            when = ""
    return short + when


def stops_export(resolved: pd.DataFrame) -> pd.DataFrame:
    """Таблица остановок для CSV/отчёта: причина, уточнение и кто её записал."""
    cols = ["Начало", "Конец", "Минут", "Сообщение станка", "Заметка смены",
            "Причина", "Подробно", "Статус", "Записал"]
    if resolved.empty:
        return pd.DataFrame(columns=cols)
    blank = pd.Series("", index=resolved.index)
    detail = resolved.get("detail", blank).fillna("")
    by = resolved.get("by_name", blank).fillna("")
    ts = resolved.get("decided_ts", blank).fillna("")
    return pd.DataFrame({
        "Начало": resolved["start"].dt.strftime("%d.%m.%Y %H:%M"),
        "Конец": resolved["end"].dt.strftime("%d.%m.%Y %H:%M"),
        "Минут": resolved["minutes"].round(0).astype(int),
        "Сообщение станка": resolved["message"].replace("", "—"),
        "Заметка смены": resolved["note"].replace("", "—"),
        "Причина": resolved["category"],
        "Подробно": detail.replace("", "—"),
        "Статус": resolved["status"].map(STATUS_TEXT).fillna(""),
        "Записал": [_author_text(n, t) for n, t in zip(by, ts)],
    })


def build_report_html(res: OEEResult, resolved: pd.DataFrame, reasons: pd.DataFrame,
                      start_label: str) -> str:
    """Самодостаточный HTML-отчёт для руководителя (открывается в браузере, печатается в PDF)."""
    e = html.escape
    comp = plan_completion(res)
    kpis = [
        ("План, годных", f"{fmt_int(res.target_good)} шт"),
        ("Принято годных", f"{fmt_int(res.good)} шт"),
        ("Недовыпуск", f"{fmt_int(res.shortfall)} шт"),
        ("Брак", f"{fmt_int(res.rejected)} шт"),
        ("Выполнение плана", fmt_pct(comp)),
        ("OEE", fmt_pct(res.oee)),
        ("Доступность", fmt_pct(res.availability)),
        ("Производительность", fmt_pct(res.performance)),
        ("Качество", fmt_pct(res.quality)),
    ]
    cards = "".join(f'<div class="k"><div class="v">{e(v)}</div><div class="l">{e(l)}</div></div>'
                    for l, v in kpis)
    exp = stops_export(resolved)
    rows = "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in r) + "</tr>"
                   for r in exp.itertuples(index=False))
    head = "".join(f"<th>{e(c)}</th>" for c in exp.columns)
    rs = "".join(f"<tr><td>{e(r.category)}</td><td>{fmt_min(r.minutes)}</td></tr>"
                 for r in reasons.itertuples() if r.minutes > 0) or "<tr><td colspan=2>Остановок нет</td></tr>"
    notes = "".join(f"<li>{e(n)}</li>" for n in res.notes)
    now = datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>Отчёт по смене {e(res.shift_id)} · {e(res.machine_id)}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:32px;color:#1d2433;max-width:960px}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:17px;margin:28px 0 8px}}
.sub{{color:#5b6475}} .verdict{{background:#f3f6fb;border-left:5px solid #2f6fdb;padding:12px 16px;margin:16px 0;border-radius:6px}}
.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}}
.k{{border:1px solid #dde3ee;border-radius:10px;padding:12px 14px}} .v{{font-size:24px;font-weight:700}} .l{{color:#5b6475;font-size:13px}}
table{{border-collapse:collapse;width:100%;font-size:14px}} th,td{{border:1px solid #dde3ee;padding:6px 8px;text-align:left}} th{{background:#f3f6fb}}
.foot{{color:#8a93a5;font-size:12px;margin-top:28px}}
</style></head><body>
<h1>Отчёт по смене {e(res.shift_id)} · станок {e(res.machine_id)}</h1>
<div class="sub">{e(res.product)} · {e(start_label)} · плановое время {fmt_min(res.planned_min)}</div>
<div class="verdict">{e(verdict(res))}</div>
<div class="grid">{cards}</div>
<p class="sub">OEE = Доступность × Производительность × Качество. Для справки: ориентир мирового уровня — {fmt_pct(OEE_REFERENCE, 0)}.</p>
<h2>Время смены</h2>
<p>Плановое время {fmt_min(res.planned_min)}; станок работал {fmt_min(res.run_min)}; остановки {fmt_min(res.stop_min)}.
На годные изделия ушло {fmt_min(res.value_min)}.</p>
<h2>Простои по причинам</h2><table><tr><th>Причина</th><th>Время</th></tr>{rs}</table>
<h2>Остановки</h2><table><tr>{head}</tr>{rows}</table>
{"<h2>Примечания к данным</h2><ul>" + notes + "</ul>" if notes else ""}
<div class="foot">Сформировано {now}. Данные: файлы смены. Причины остановок предложены ИИ; подтвердил или исправил сотрудник, его фамилия указана в колонке «Записал».</div>
</body></html>"""
