"""Прогноз потерь в деньгах и рекомендации (чистые функции, без Streamlit).

Что считаем: сколько изделий смена потеряла относительно идеальной работы станка (остановки,
замедление, брак), и во сколько это обходится за смену, сутки, неделю, месяц, год — ЕСЛИ каждая
смена будет такой же. Цену изделия задаёт пользователь: в выданных данных её нет.
Рекомендации строятся по правилам на реальных цифрах смены; причины брака данные не содержат.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import pandas as pd

from config import CAT_BREAKDOWN, CAT_MATERIAL
from oee_calc import OEEResult
from summary import fmt_int, fmt_min, fmt_pct, pieces_losses

PERIODS = [("Смена", "shift"), ("Сутки", "day"), ("Неделя", "week"), ("Месяц", "month"), ("Год", "year")]


@dataclass
class Assumptions:
    unit_cost: float = 500.0      # стоимость одного изделия, тг (вводит пользователь)
    shifts_per_day: float = 3.0   # смен в сутки
    days_per_week: float = 7.0    # рабочих дней в неделю

    def factors(self) -> dict:
        day = self.shifts_per_day
        week = day * self.days_per_week
        return {"shift": 1.0, "day": day, "week": week, "month": week * 52 / 12, "year": week * 52}


@dataclass
class Rec:
    title: str
    text: str
    pieces_per_shift: float = 0.0     # сколько изделий за смену вернёт эта мера (оценка)


def fmt_money(x: Optional[float]) -> str:
    """1 234 567 → «1,23 млн тг»; меньше миллиона — «123 456 тг»."""
    if x is None:
        return "—"
    a = abs(x)
    if a >= 1e9:
        return f"{x / 1e9:.2f}".replace(".", ",") + " млрд тг"
    if a >= 1e6:
        return f"{x / 1e6:.2f}".replace(".", ",") + " млн тг"
    return fmt_int(x) + " тг"


def loss_sources(res: OEEResult) -> Optional[pd.DataFrame]:
    """Потери изделий за одну смену по источникам: остановки, замедление, брак."""
    loss = pieces_losses(res)
    if loss is None:
        return None
    return pd.DataFrame({
        "source": ["Остановки", "Работа медленнее нормы", "Брак"],
        "pieces": [loss["stops"], loss["speed"], loss["quality"]],
    })


def money_table(res: OEEResult, a: Assumptions) -> Optional[pd.DataFrame]:
    """Строки — источники потерь и итог; столбцы — периоды (деньги)."""
    src = loss_sources(res)
    if src is None:
        return None
    f = a.factors()
    rows = []
    for _, r in src.iterrows():
        rows.append({"Источник": r["source"], "Изделий за смену": r["pieces"],
                     **{name: r["pieces"] * a.unit_cost * f[key] for name, key in PERIODS}})
    total = {"Источник": "Всего", "Изделий за смену": float(src["pieces"].sum()),
             **{name: float(src["pieces"].sum()) * a.unit_cost * f[key] for name, key in PERIODS}}
    return pd.DataFrame(rows + [total])


def defect_what_if(res: OEEResult, defect_share: float, a: Assumptions) -> dict:
    """Что если доля брака будет defect_share (0..1) при том же выпуске: потери в изделиях и деньгах."""
    produced = res.produced or 0
    scrap = produced * defect_share
    f = a.factors()
    return {"scrap_shift": scrap, **{key: scrap * a.unit_cost * f[key] for _, key in PERIODS}}


def scenario(res: OEEResult, a: Assumptions, stops_cut: float = 0.0, speed_cut: float = 0.0,
             defect_share: Optional[float] = None) -> Optional[dict]:
    """Сколько изделий и денег вернёт сокращение остановок/замедления на stops_cut/speed_cut (доли 0..1)
    и снижение брака до defect_share. Считается от текущей смены."""
    loss = pieces_losses(res)
    if loss is None:
        return None
    back = loss["stops"] * stops_cut + loss["speed"] * speed_cut
    if defect_share is not None and res.produced:
        back += max(0.0, loss["quality"] - res.produced * defect_share)
    f = a.factors()
    return {"pieces_shift": back, **{key: back * a.unit_cost * f[key] for _, key in PERIODS}}


def recommendations(res: OEEResult, reasons: pd.DataFrame, series: Optional[pd.DataFrame],
                    a: Assumptions, unconfirmed: int = 0) -> List[Rec]:
    """Короткий список мер: что сделать, чтобы вернуть больше всего изделий. Только по данным смены."""
    out: List[Rec] = []
    loss = pieces_losses(res)
    if loss is None:
        return [Rec("Восстановить связь со станком",
                    f"Связь пропадала на {fmt_min(res.unknown_min)}: OEE и потери посчитать нельзя. "
                    "Проверьте канал передачи данных контроллера.")]

    # 1. остановки: главная причина по минутам
    stop_min = float(reasons["minutes"].sum()) if reasons is not None and len(reasons) else 0.0
    if stop_min > 0 and loss["stops"] > 0:
        top = reasons.sort_values("minutes", ascending=False).iloc[0]
        share = top["minutes"] / stop_min
        gain = loss["stops"] * 0.25
        hint = {
            CAT_BREAKDOWN: "Разберите причину по заметкам и сообщениям станка, добавьте узел в план профилактики.",
            CAT_MATERIAL: "Согласуйте с подвозом график подачи сырья и держите запас у станка на смену.",
        }.get(top["category"], "Уточните причину и закрепите ответственного за её устранение.")
        out.append(Rec(
            f"Сократить простой «{top['category']}»",
            f"На него пришлось {fmt_min(top['minutes'])} из {fmt_min(stop_min)} простоев ({fmt_pct(share, 0)}). {hint} "
            f"Если сократить остановки на четверть, смена вернёт около {fmt_int(gain)} шт.", gain))
    # 2. замедление
    if loss["speed"] > 0 and series is not None and len(series):
        gain = loss["speed"] * 0.5
        out.append(Rec(
            "Найти, почему станок замедляется",
            f"Найдено серий замедления: {len(series)}, всего {fmt_min(float(series['lost_min'].sum()))}. "
            f"Сопоставьте время серий с сменой материала, настройками и температурой. Если убрать половину "
            f"замедлений, смена вернёт около {fmt_int(gain)} шт.", gain))
    # 3. брак
    if res.produced and res.rejected:
        share = res.rejected / res.produced
        gain = res.rejected * 0.5
        out.append(Rec(
            "Снизить брак",
            f"Брак {fmt_pct(share)} ({fmt_int(res.rejected)} из {fmt_int(res.produced)} шт). В данных есть только "
            "итоговая сводка ОТК, поэтому причину по циклам не определить: попросите ОТК фиксировать брак с "
            f"номером цикла и временем. Если снизить брак вдвое, смена вернёт около {fmt_int(gain)} шт.", gain))
    # 4. дисциплина данных
    if unconfirmed:
        out.append(Rec("Подтвердить причины остановок",
                       f"Не подтверждено причин: {unconfirmed}. Чем точнее записи, тем надёжнее эти рекомендации."))
    return sorted(out, key=lambda r: -r.pieces_per_shift)
