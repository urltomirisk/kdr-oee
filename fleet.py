"""Сводка по всем станкам: потери в штуках и деньгах с настройками каждого станка.

У каждого станка своя цена изделия, число смен в сутки и рабочих дней в неделю (таблица machines),
поэтому потери разных станков не смешиваются «по одной цене». По каждому станку берётся среднее по
сменам набора данных, где связь была и OEE считается; смены без связи в среднее не входят.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

from data_loader import DataLoadError, ShiftData
from forecast import PERIODS, Assumptions
from oee_calc import compute_shift_oee
from summary import pieces_losses


def machine_assumptions(row) -> Assumptions:
    """Assumptions из строки таблицы machines (Series или dict)."""
    return Assumptions(unit_cost=float(row["unit_price"]), shifts_per_day=float(row["shifts_per_day"]),
                       days_per_week=float(row["days_per_week"]))


def fleet_losses(data: ShiftData) -> pd.DataFrame:
    """По строке на каждую смену набора: OEE и потери в штуках (None, если данных не хватает)."""
    rows = []
    shifts = data["shifts"]
    for m, s, st in zip(shifts["machine_id"], shifts["shift_id"], shifts["start"]):
        try:
            res = compute_shift_oee(data, m, s)
        except DataLoadError:
            continue
        loss = pieces_losses(res)
        rows.append({"machine_id": m, "shift_id": s, "product": res.product, "start": st, "oee": res.oee,
                     "complete": loss is not None, "stops": loss["stops"] if loss else None,
                     "speed": loss["speed"] if loss else None, "quality": loss["quality"] if loss else None,
                     "good": res.good, "target": res.target_good, "availability": res.availability,
                     "performance": res.performance, "quality_rate": res.quality})
    return pd.DataFrame(rows, columns=["machine_id", "shift_id", "product", "start", "oee", "complete", "stops",
                                       "speed", "quality", "good", "target", "availability", "performance",
                                       "quality_rate"])


def fleet_summary(losses: pd.DataFrame, machines: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Строка на станок + итог. Деньги считаются по настройкам именно этого станка."""
    if losses.empty:
        return None
    params = machines.set_index("machine_id")
    out = []
    for m, g in losses.groupby("machine_id", sort=True):
        ok = g[g["complete"]]
        p = params.loc[m] if m in params.index else None
        a = machine_assumptions(p) if p is not None else Assumptions()
        f = a.factors()
        pieces = float(ok[["stops", "speed", "quality"]].sum(axis=1).mean()) if len(ok) else 0.0
        row = {"Станок": m, "Изделие": g["product"].iloc[0] if "product" in g else "",
               "Смен в данных": len(g), "Смен без связи": int((~g["complete"]).sum()),
               "OEE средний": float(ok["oee"].mean()) if len(ok) else None,
               "Потери за смену, шт": pieces, "Цена изделия, тг": a.unit_cost,
               "Смен в сутки": a.shifts_per_day, "Дней в неделю": a.days_per_week,
               "Цена задана": bool(p is not None and not p["is_default"])}
        for name, key in PERIODS:
            row[name] = pieces * a.unit_cost * f[key]
        out.append(row)
    df = pd.DataFrame(out)
    total = {"Станок": "Всего", "Изделие": "", "Смен в данных": int(df["Смен в данных"].sum()),
             "Смен без связи": int(df["Смен без связи"].sum()), "OEE средний": None,
             "Потери за смену, шт": float(df["Потери за смену, шт"].sum()), "Цена изделия, тг": None,
             "Смен в сутки": None, "Дней в неделю": None, "Цена задана": bool(df["Цена задана"].all())}
    for name, _ in PERIODS:
        total[name] = float(df[name].sum())
    return pd.concat([df, pd.DataFrame([total])], ignore_index=True)


def machine_comparison(losses: pd.DataFrame, data: ShiftData, machines: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Сравнение станков: изделие, гнёзда, идеальный цикл, способ подключения и средние показатели OEE.

    Показатели усредняются по сменам с данными (связь была); источник: таблицы shift_results (готовые расчёты)
    и shifts (изделие, гнёзда, цикл). Станки отличаются изделием и способом подключения, поэтому
    сравниваются безразмерные доли (доступность, производительность, качество, OEE), а не штуки.
    """
    if losses.empty:
        return None
    shifts = data["shifts"]
    iface = machines.set_index("machine_id")["interface"] if "interface" in machines else pd.Series(dtype=str)
    rows = []
    for m, g in losses.groupby("machine_id", sort=True):
        ok = g[g["complete"]]
        sh = shifts[shifts["machine_id"] == m].iloc[0]
        avg = lambda col: float(ok[col].mean()) if len(ok) and ok[col].notna().any() else None   # noqa: E731
        rows.append({"Станок": m, "Изделие": str(sh.get("product", "")), "Гнёзд": int(sh["active_cavities"]),
                     "Идеальный цикл, с": float(sh["ideal_cycle_s"]),
                     "Подключение": (iface.get(m, "") or "не указано"), "Смен": len(g),
                     "Смен без связи": int((~g["complete"]).sum()), "Доступность": avg("availability"),
                     "Производительность": avg("performance"), "Качество": (float(g["quality_rate"].mean()) if g["quality_rate"].notna().any() else None), "OEE": avg("oee")})
    return pd.DataFrame(rows)
