"""Аналитика потока циклов: серии замедления (потери скорости)."""
from __future__ import annotations

import pandas as pd

from config import SLOW_FACTOR, SLOW_MIN_CYCLES

SERIES_COLUMNS = ["first_cycle", "last_cycle", "start", "end", "n_cycles",
                  "minimum_cycle_s", "typical_cycle_s", "lost_min"]


def is_slow(duration_s: float, ideal_cycle_s: float, factor: float = SLOW_FACTOR) -> bool:
    return duration_s > ideal_cycle_s * factor


def detect_slow_series(cycles: pd.DataFrame, ideal_cycle_s: float,
                       factor: float = SLOW_FACTOR, min_len: int = SLOW_MIN_CYCLES) -> pd.DataFrame:
    """Серии подряд идущих замедленных циклов.

    cycles: колонки cycle_no, end, duration_s. lost_min — сколько минут сверх нормы
    ушло на эти циклы (сумма «фактическая длительность − идеальная»).
    """
    if cycles is None or cycles.empty:
        return pd.DataFrame(columns=SERIES_COLUMNS)
    c = cycles.sort_values("cycle_no").reset_index(drop=True)
    rows, cur = [], []

    def flush():
        if len(cur) >= min_len:
            seg = c.loc[cur]
            first = seg.iloc[0]
            rows.append({
                "first_cycle": int(first["cycle_no"]), "last_cycle": int(seg.iloc[-1]["cycle_no"]),
                "start": first["end"] - pd.Timedelta(seconds=float(first["duration_s"])),
                "end": seg.iloc[-1]["end"], "n_cycles": len(seg),
                "minimum_cycle_s": float(seg["duration_s"].min()),
                "typical_cycle_s": float(seg["duration_s"].median()),
                "lost_min": float((seg["duration_s"] - ideal_cycle_s).sum() / 60.0),
            })

    prev_no = None
    for i, r in c.iterrows():
        slow = is_slow(r["duration_s"], ideal_cycle_s, factor)
        consecutive = prev_no is not None and r["cycle_no"] == prev_no + 1
        if slow and (not cur or consecutive):
            cur.append(i)
        else:
            flush()
            cur = [i] if slow else []
        prev_no = r["cycle_no"]
    flush()
    return pd.DataFrame(rows, columns=SERIES_COLUMNS)
