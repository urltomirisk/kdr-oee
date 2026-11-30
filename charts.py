"""Графики Plotly: таймлайн смены, водопад потерь, причины простоев, скорость циклов.

Все функции принимают theme="light" | "dark" и рисуют в цветах выбранной темы.
Панель инструментов Plotly скрыта (CHART_CONFIG): мастеру она не нужна и мешает на телефоне.
"""
from __future__ import annotations

import plotly.graph_objects as go

from config import CAT_BREAKDOWN, CAT_CHANGEOVER, CAT_CLARIFY, CAT_MATERIAL, CAT_OTHER
from oee_calc import OEEResult
from timefmt import fmt_span

CHART_CONFIG = {"displayModeBar": False, "displaylogo": False, "scrollZoom": False, "responsive": True}

_MID = dict(text=None, muted="#8a93a5", grid="rgba(128,128,128,.22)", work="#a9b3c4", brk="rgba(128,128,128,.14)",
            brk_pat="rgba(128,128,128,.38)", nosig="#3a3f4b", bar="#7b8aa3", accent="#3f7fe6", line="#8a93a5",
            ok="#8f99ab", on_work="#1b2230", hover_bg=None, hover_fg=None, edge="rgba(128,128,128,.0)",
            cat={CAT_BREAKDOWN: "#e5484d", CAT_CHANGEOVER: "#e0902a", CAT_MATERIAL: "#3b82c4",
                 CAT_OTHER: "#8a6fc4", CAT_CLARIFY: "#8f99ab"})
# Цвета не зависят от темы: текст и подсказки берёт сама тема Streamlit, остальное — средние тона.
PALETTES = {"light": _MID, "dark": _MID}


def pal(theme: str = "light") -> dict:
    return PALETTES.get(theme, PALETTES["light"])


def _base(fig: go.Figure, p: dict, height: int, **kw) -> go.Figure:
    layout = dict(
        height=height, font=dict(family="Manrope, Segoe UI, Arial, sans-serif", size=14),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", dragmode=False,
        hoverlabel=dict(font=dict(size=14)),
    )
    layout.update(kw)
    fig.update_layout(**layout)
    return fig


def _naive(ts):
    """Локальное время смены без часового пояса (так проще для оси времени)."""
    return ts.tz_localize(None)


def timeline_figure(states, resolved, t0, t1, theme: str = "light") -> go.Figure:
    """Полоса смены: работа / остановки (цвет = причина) / перерыв / нет связи."""
    p = pal(theme)
    cat_by_stop, detail_by_stop = {}, {}
    if resolved is not None and not resolved.empty:
        cat_by_stop = dict(zip(resolved["stop_id"], resolved["category"]))
        if "detail" in resolved:
            detail_by_stop = dict(zip(resolved["stop_id"], resolved["detail"]))

    groups: dict = {}
    for _, r in states.sort_values("start").iterrows():
        if r["state"] == "RUN":
            label = "Работа"
        elif r["state"] == "BREAK":
            label = "Перерыв"
        elif r["state"] == "NO_SIGNAL":
            label = "Нет связи"
        elif r["state"] == "STOP":
            label = f"Простой: {cat_by_stop.get(r['record_id'], CAT_CLARIFY)}"
        else:
            continue
        groups.setdefault(label, []).append(r)

    colors = {"Работа": p["work"], "Перерыв": p["brk"], "Нет связи": p["nosig"]}
    for cat, col in p["cat"].items():
        colors[f"Простой: {cat}"] = col

    fig = go.Figure()
    for label, items in groups.items():
        mins = [(r["end"] - r["start"]).total_seconds() / 60.0 for r in items]
        marker = dict(color=colors.get(label, p["ok"]), line=dict(color="rgba(128,128,128,.35)", width=1))
        if label == "Перерыв":
            marker["pattern"] = dict(shape="/", fgcolor=p["brk_pat"], bgcolor=p["brk"], size=7)
        fig.add_trace(go.Bar(
            name=label, y=["Смена"] * len(items), x=[m * 60_000 for m in mins],
            base=[_naive(r["start"]) for r in items], orientation="h", marker=marker,
            text=[f"{m:.0f} мин" if m >= 15 else "" for m in mins],
            textposition="inside", insidetextanchor="middle",
            textfont=dict(color=p["on_work"] if label in ("Работа", "Перерыв") else "#ffffff", size=14),
            customdata=[[r["record_id"], fmt_span(r["start"], r["end"]), f"{m:.0f} мин",
                         detail_by_stop.get(r["record_id"], "")] for r, m in zip(items, mins)],
            hovertemplate=("<b>%{fullData.name}</b><br>%{customdata[1]} · %{customdata[2]}"
                           "<br>%{customdata[3]}<extra></extra>"),
        ))
    _base(fig, p, 190, barmode="overlay", clickmode="event+select",
          margin=dict(l=4, r=4, t=8, b=60),
          xaxis=dict(type="date", range=[_naive(t0), _naive(t1)], tickformat="%H:%M<br>%d.%m", dtick=3_600_000,
                     gridcolor=p["grid"], fixedrange=True),
          yaxis=dict(visible=False, fixedrange=True),
          legend=dict(orientation="h", yanchor="top", y=-0.25, x=0, font=dict(size=13)))
    return fig


def loss_waterfall(res: OEEResult, theme: str = "light") -> go.Figure:
    """Из плановых минут — сколько ушло на остановки, замедление, брак и сколько на годные изделия."""
    p = pal(theme)
    labels = ["Плановое<br>время", "Остановки", "Работа<br>медленнее", "Брак", "Время<br>на годные"]
    vals = [res.planned_min, -res.loss_stops_min, -res.loss_speed_min, -res.loss_quality_min, 0]
    text = [f"{res.planned_min:.0f}", f"−{res.loss_stops_min:.0f}", f"−{res.loss_speed_min:.0f}",
            f"−{res.loss_quality_min:.0f}", f"{res.value_min:.0f}"]
    fig = go.Figure(go.Waterfall(
        x=labels, y=vals, measure=["absolute", "relative", "relative", "relative", "total"],
        text=text, textposition="outside", textfont=dict(size=15),
        connector=dict(line=dict(color=p["grid"])),
        decreasing=dict(marker=dict(color=p["cat"][CAT_BREAKDOWN])),
        increasing=dict(marker=dict(color=p["bar"])),
        totals=dict(marker=dict(color=p["accent"])),
        hovertemplate="%{x}: %{text} мин<extra></extra>",
    ))
    _base(fig, p, 340, margin=dict(l=4, r=4, t=24, b=8), showlegend=False,
          yaxis=dict(title="минуты", gridcolor=p["grid"], fixedrange=True),
          xaxis=dict(fixedrange=True))
    return fig


def reasons_chart(reasons, theme: str = "light") -> go.Figure:
    """Минуты простоя по причинам (только ненулевые)."""
    p = pal(theme)
    df = reasons[reasons["minutes"] > 0]
    fig = go.Figure(go.Bar(
        x=df["minutes"], y=df["category"], orientation="h",
        marker=dict(color=[p["cat"].get(c, p["ok"]) for c in df["category"]]),
        text=[f"{m:.0f} мин" for m in df["minutes"]], textposition="auto",
        textfont=dict(size=14, color="#ffffff"),
        hovertemplate="%{y}: %{x:.0f} мин<extra></extra>",
    ))
    _base(fig, p, max(150, 62 * len(df) + 50), margin=dict(l=4, r=4, t=8, b=8),
          xaxis=dict(title="минуты", gridcolor=p["grid"], fixedrange=True),
          yaxis=dict(autorange="reversed", fixedrange=True))
    return fig


def oee_compare_chart(table, theme: str = "light") -> go.Figure:
    """Сравнение смен по OEE (table: колонки label, oee в долях)."""
    p = pal(theme)
    t = table.dropna(subset=["oee"])
    fig = go.Figure(go.Bar(
        x=t["label"], y=t["oee"] * 100, marker=dict(color=p["accent"]),
        text=[f"{v * 100:.1f}".replace(".", ",") + " %" for v in t["oee"]], textposition="outside",
        textfont=dict(size=15),
        hovertemplate="%{x}: %{y:.1f} %<extra></extra>",
    ))
    _base(fig, p, 300, margin=dict(l=4, r=4, t=24, b=8),
          yaxis=dict(title="OEE, %", range=[0, 105], gridcolor=p["grid"], fixedrange=True),
          xaxis=dict(fixedrange=True))
    return fig


def machine_compare_chart(table, theme: str = "light") -> go.Figure:
    """Сравнение станков: доступность, производительность, качество и OEE (доли 0..1) столбцами по станкам."""
    p = pal(theme)
    colors = [p["accent"], p["cat"][CAT_CHANGEOVER], p["cat"][CAT_MATERIAL], p["cat"][CAT_BREAKDOWN]]
    parts = ["Доступность", "Производительность", "Качество", "OEE"]
    fig = go.Figure()
    for i, (_, r) in enumerate(table.iterrows()):
        vals = [None if r[k] is None or r[k] != r[k] else r[k] * 100 for k in parts]
        fig.add_trace(go.Bar(
            name=str(r["Станок"]), x=parts, y=vals, marker=dict(color=colors[i % len(colors)]),
            text=["" if v is None else f"{v:.1f}".replace(".", ",") + " %" for v in vals], textposition="outside",
            hovertemplate="%{x}: %{y:.1f} %<extra>" + str(r["Станок"]) + "</extra>"))
    _base(fig, p, 340, barmode="group", margin=dict(l=4, r=4, t=24, b=8),
          yaxis=dict(title="%", range=[0, 112], gridcolor=p["grid"], fixedrange=True), xaxis=dict(fixedrange=True),
          legend=dict(orientation="h", y=1.12))
    return fig


def cycle_chart(cycles, ideal_cycle_s: float, t0=None, t1=None, slow_factor: float = 1.10,
                series=None, theme: str = "light") -> go.Figure:
    """Длительность каждого цикла: норма — серые точки, замедленные — оранжевые.
    series — серии замедления (подсвечиваются полосой на фоне)."""
    p = pal(theme)
    warn = p["cat"][CAT_CHANGEOVER]
    fig = go.Figure()
    if series is not None and len(series):
        for _, s in series.iterrows():
            fig.add_vrect(x0=_naive(s["start"]), x1=_naive(s["end"]), fillcolor=warn, opacity=0.16,
                          line_width=0, layer="below")
    if cycles is not None and not cycles.empty:
        x = [_naive(t) for t in cycles["end"]]
        slow = cycles["duration_s"] > ideal_cycle_s * slow_factor
        for mask, name, color, size in ((~slow, "В норме", p["ok"], 6), (slow, "Дольше нормы", warn, 8)):
            if mask.any():
                fig.add_trace(go.Scatter(
                    x=[xi for xi, m in zip(x, mask) if m], y=cycles.loc[mask, "duration_s"], mode="markers",
                    name=name, marker=dict(color=color, size=size),
                    hovertemplate="%{x|%d.%m %H:%M:%S}<br>цикл %{y:.0f} с<extra>" + name + "</extra>"))
    fig.add_hline(y=ideal_cycle_s, line_dash="dash", line_color=p["line"],
                  annotation_text=f"норма {ideal_cycle_s:g} с", annotation_position="top left",
                  annotation_font=dict(size=13, color=p["muted"]))
    top = (cycles["duration_s"].max() if cycles is not None and not cycles.empty else ideal_cycle_s)
    xaxis = dict(type="date", tickformat="%H:%M<br>%d.%m", gridcolor=p["grid"], fixedrange=True)
    if t0 is not None and t1 is not None:
        xaxis["range"] = [_naive(t0), _naive(t1)]
    _base(fig, p, 270, margin=dict(l=4, r=4, t=8, b=50), xaxis=xaxis,
          yaxis=dict(title="секунд на цикл", range=[0, max(top, ideal_cycle_s) * 1.3],
                     gridcolor=p["grid"], fixedrange=True),
          legend=dict(orientation="h", yanchor="top", y=-0.18, x=0, font=dict(size=13)))
    return fig


def money_chart(table, period: str = "Год", theme: str = "light") -> go.Figure:
    """Потери в деньгах по источникам за выбранный период (table — результат forecast.money_table)."""
    p = pal(theme)
    t = table[table["Источник"] != "Всего"]
    cols = [p["cat"][CAT_BREAKDOWN], p["cat"][CAT_CHANGEOVER], p["cat"][CAT_OTHER]]
    vals = [v / 1e6 for v in t[period]]
    fig = go.Figure(go.Bar(
        x=list(t["Источник"]), y=vals, marker=dict(color=cols[:len(vals)]),
        text=[f"{v:.1f}".replace(".", ",") + " млн" for v in vals], textposition="outside",
        textfont=dict(size=15),
        hovertemplate="%{x}: %{y:.2f} млн тг<extra></extra>"))
    _base(fig, p, 300, margin=dict(l=4, r=4, t=24, b=8), showlegend=False,
          yaxis=dict(title="млн тг", gridcolor=p["grid"], fixedrange=True, rangemode="tozero"),
          xaxis=dict(fixedrange=True))
    return fig


def fleet_chart(table, period: str = "Год", theme: str = "light") -> go.Figure:
    """Потери в деньгах по станкам за период (table — результат fleet.fleet_summary без строки «Всего»)."""
    p = pal(theme)
    t = table[table["Станок"] != "Всего"]
    vals = [v / 1e6 for v in t[period]]
    fig = go.Figure(go.Bar(
        x=list(t["Станок"]), y=vals, marker=dict(color=p["accent"]),
        text=[f"{v:.1f}".replace(".", ",") + " млн" for v in vals], textposition="outside",
        textfont=dict(size=15), hovertemplate="%{x}: %{y:.2f} млн тг<extra></extra>"))
    _base(fig, p, 300, margin=dict(l=4, r=4, t=24, b=8), showlegend=False,
          yaxis=dict(title="млн тг", gridcolor=p["grid"], fixedrange=True, rangemode="tozero"),
          xaxis=dict(fixedrange=True))
    return fig
