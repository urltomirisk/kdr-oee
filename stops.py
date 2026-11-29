"""Сборка таблицы остановок: STOP из states + сообщение станка + заметка мастера.

Правила из README кейса:
* сообщение ищем ВНУТРИ интервала остановки (того же станка и смены);
* заметка может лишь частично перекрывать остановку и обычно начинается чуть позже —
  сопоставляем по пересечению интервалов, а не по равенству времени;
* минуты берём по границам STOP.
"""
from __future__ import annotations

from typing import List

import pandas as pd

from data_loader import ShiftData

STOP_COLUMNS = [
    "stop_id", "kind", "start", "end", "minutes",
    "message_id", "message_time", "message",
    "note_id", "note_start", "note_end", "note",
]


def _overlap_s(a0, a1, b0, b1) -> float:
    return max((min(a1, b1) - max(a0, b0)).total_seconds(), 0.0)


def build_stops(data: ShiftData, machine_id: str, shift_id: str) -> pd.DataFrame:
    """Одна строка = одна остановка (STOP) или потеря связи (NO_SIGNAL).

    kind: 'STOP' — классифицируем причину; 'NO_SIGNAL' — данных нет, причину не угадываем.
    """
    states = data.for_shift("states", machine_id, shift_id)
    msgs = data.for_shift("messages", machine_id, shift_id)
    notes = data.for_shift("notes", machine_id, shift_id)

    stops = states[states["state"].isin(["STOP", "NO_SIGNAL"])].sort_values("start")
    rows: List[dict] = []
    for _, st in stops.iterrows():
        row = {
            "stop_id": st["record_id"], "kind": st["state"],
            "start": st["start"], "end": st["end"],
            "minutes": (st["end"] - st["start"]).total_seconds() / 60.0,
            "message_id": "", "message_time": pd.NaT, "message": "",
            "note_id": "", "note_start": pd.NaT, "note_end": pd.NaT, "note": "",
        }
        if st["state"] == "STOP":
            if not msgs.empty:
                inside = msgs[(msgs["time"] >= st["start"]) & (msgs["time"] < st["end"])].sort_values("time")
                if not inside.empty:
                    row["message_id"] = ", ".join(inside["record_id"])
                    row["message_time"] = inside["time"].iloc[0]
                    row["message"] = " / ".join(inside["message"].str.strip())
            if not notes.empty:
                ov = notes.assign(_ov=[_overlap_s(st["start"], st["end"], n0, n1)
                                       for n0, n1 in zip(notes["start"], notes["end"])])
                ov = ov[ov["_ov"] > 0].sort_values("_ov", ascending=False)
                if not ov.empty:
                    row["note_id"] = ", ".join(ov["record_id"])
                    row["note_start"] = ov["start"].iloc[0]
                    row["note_end"] = ov["end"].iloc[0]
                    row["note"] = " / ".join(ov["comment"].str.strip())
        rows.append(row)

    return pd.DataFrame(rows, columns=STOP_COLUMNS)
