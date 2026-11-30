"""Журнал расхождений станка и мастера.

Одну остановку описывают двое: станок (сообщение контроллера) и мастер (заметка). Записи могут противоречить друг
другу, либо причина не названа нигде, либо мастер исправил подсказку ИИ. Чтобы такие случаи не терялись, они собираются
в один список со статусом: «Открыто» (причину ещё никто не подтвердил) или «Решено» (кто и когда записал причину).

Источники: остановки из таблиц hist_states / hist_messages / hist_notes (stops.build_stops), подсказка ИИ
(ai_reasoning.classify) и выбор человека из таблицы decisions (кто и когда).
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

from ai_reasoning import classify
from config import CATEGORIES
from data_loader import ShiftData
from decisions import load_decisions
from stops import build_stops
from timefmt import fmt_dt, fmt_span

KIND_CONTRADICT = "Станок и мастер противоречат"
KIND_NO_REASON = "Причина нигде не названа"
KIND_CORRECTED = "Мастер исправил подсказку ИИ"
COLUMNS = ["Статус", "Тип расхождения", "Станок", "Смена", "Остановка", "Минут", "Сообщение станка", "Заметка мастера",
           "Что нашла система", "Причина (решение)", "Записал", "Когда записано"]


def conflict_log(data: ShiftData, dataset_id: str = "", mode: Optional[str] = None,
                 machine: Optional[str] = None, shift: Optional[str] = None) -> pd.DataFrame:
    """Все расхождения набора (или одной смены, если заданы machine и shift). Открытые идут первыми."""
    rows = []
    shifts = data["shifts"]
    for m, s in zip(shifts["machine_id"], shifts["shift_id"]):
        if (machine and m != machine) or (shift and s != shift):
            continue
        stops = build_stops(data, m, s)
        if stops.empty:
            continue
        decisions = load_decisions(m, s, dataset_id)
        for _, st in stops[stops["kind"] == "STOP"].iterrows():
            a = classify(st["message"], st["note"], mode=mode)
            dec = decisions.get(st["stop_id"])
            decided = bool(dec) and dec.get("category") in CATEGORIES
            if a.conflict:
                kind = KIND_CONTRADICT if a.explanation.startswith("Записи противоречат") else KIND_NO_REASON
            elif decided and dec["category"] != a.category:
                kind = KIND_CORRECTED
            else:
                continue
            when = ""
            if dec and dec.get("ts"):
                try:
                    when = fmt_dt(pd.Timestamp(dec["ts"]))
                except (ValueError, TypeError):
                    when = str(dec["ts"])
            rows.append({
                "Статус": "Решено" if decided else "Открыто", "Тип расхождения": kind, "Станок": m, "Смена": s,
                "Остановка": fmt_span(st["start"], st["end"]), "Минут": float(st["minutes"]),
                "Сообщение станка": st["message"] or "нет записи", "Заметка мастера": st["note"] or "нет записи",
                "Что нашла система": a.explanation,
                "Причина (решение)": (dec["category"] + (f": {dec['detail']}" if dec.get("detail") else "")) if decided else "",
                "Записал": (dec.get("by_name") or dec.get("by") or "") if decided else "",
                "Когда записано": when if decided else "", "_start": st["start"]})
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(rows)
    df["_open"] = (df["Статус"] != "Открыто").astype(int)
    df = df.sort_values(["_open", "_start"]).drop(columns=["_open", "_start"]).reset_index(drop=True)
    return df[COLUMNS]
