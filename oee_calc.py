"""Расчёт OEE смены. Формулы зашиты намеренно и объяснены в комментариях.

Доступность     A = Время работы / Плановое время
Производительность P = Фактически выпущено / Идеальный выпуск за время работы
                     = выпущено * (ideal_cycle_s / active_cavities) / время_работы_с
Качество        Q = Годные / Всего выпущено
OEE = A * P * Q

Важно (README кейса):
* planned_seconds УЖЕ без планового перерыва — второй раз его не вычитаем;
* минуты остановок берём по границам STOP;
* при потере связи (NO_SIGNAL) часть смены неизвестна: A, P, OEE честно не
  считаем, а показываем покрытие данными.

Запуск самопроверки:  python oee_calc.py
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import pandas as pd

from config import (CHECK_TOLERANCE_PCT, CONTROL_MACHINE_ID, CONTROL_OEE_PCT,
                    CONTROL_SHIFT_ID, DATA_DIR)
from data_loader import DataLoadError, ShiftData, get_shift_row, load_data


# ---------------------------------------------------------------- формулы
def availability(run_s: float, planned_s: float) -> float:
    return run_s / planned_s


def performance(produced: float, ideal_s_per_piece: float, run_s: float) -> float:
    ideal_time_s = produced * ideal_s_per_piece      # за сколько можно было сделать идеально
    return ideal_time_s / run_s


def quality(good: float, produced: float) -> float:
    return good / produced


def oee_value(a: float, p: float, q: float) -> float:
    return a * p * q


# ---------------------------------------------------------------- результат
@dataclass
class OEEResult:
    machine_id: str
    shift_id: str
    product: str
    # время, минуты
    planned_min: float
    run_min: float
    stop_min: float
    unknown_min: float            # NO_SIGNAL
    coverage_pct: float           # доля планового времени, по которой есть данные
    # выпуск, шт
    ideal_cycle_s: float
    cavities: int
    ideal_s_per_piece: float
    produced: Optional[float]
    rejected: Optional[float]
    good: Optional[float]
    target_good: float
    shortfall: Optional[float]    # недовыпуск (не меньше 0)
    theoretical_max: float
    # доли (0..1), None — «не определено»
    availability: Optional[float]
    performance: Optional[float]
    quality: Optional[float]
    oee: Optional[float]
    # потери в минутах «эквивалента плана» (для водопада потерь)
    loss_stops_min: Optional[float] = None
    loss_speed_min: Optional[float] = None
    loss_quality_min: Optional[float] = None
    value_min: Optional[float] = None     # время, ушедшее на годные изделия
    quality_scope: str = "whole_shift"
    notes: List[str] = field(default_factory=list)

    @property
    def is_complete(self) -> bool:
        return self.oee is not None

    def pct(self, name: str, digits: int = 1) -> str:
        v = getattr(self, name)
        return "—" if v is None else f"{v * 100:.{digits}f} %".replace(".", ",")


# ---------------------------------------------------------------- вспомогательное
def _minutes_in(states: pd.DataFrame, kind: str, t0, t1) -> float:
    """Сумма минут состояния kind внутри [t0, t1). Интервалы включают начало, исключают конец."""
    sub = states[states["state"] == kind]
    if sub.empty:
        return 0.0
    starts = sub["start"].clip(lower=t0, upper=t1)
    ends = sub["end"].clip(lower=t0, upper=t1)
    return float(((ends - starts).dt.total_seconds().clip(lower=0)).sum() / 60.0)


def compute_shift_oee(data: ShiftData, machine_id: str, shift_id: str,
                      stop_overrides: Optional[dict] = None) -> OEEResult:
    """Считает OEE выбранной смены. Бросает DataLoadError при нехватке данных."""
    row = get_shift_row(data, machine_id, shift_id)
    if row is None:
        raise DataLoadError(f"Смена {shift_id} станка {machine_id} не найдена в shifts.csv.")

    notes: List[str] = []
    states = data.for_shift("states", machine_id, shift_id)
    if states.empty:
        raise DataLoadError(f"Для смены {shift_id} нет записей в states.csv.")

    t0, t1 = row["start"], row["end"]
    if not ((states["start"] < t1) & (states["end"] > t0)).any():
        raise DataLoadError(f"Для смены {shift_id} в states.csv нет записей внутри времени смены "
                            f"({t0:%d.%m.%Y %H:%M}-{t1:%H:%M}): проверьте даты и часовой пояс (+05:00).")
    planned_s = float(row["planned_seconds"])
    if planned_s <= 0:
        raise DataLoadError("planned_seconds должен быть больше нуля.")
    planned_min = planned_s / 60.0

    ideal_cycle_s = float(row["ideal_cycle_s"])
    cavities = int(row["active_cavities"])
    if ideal_cycle_s <= 0 or cavities <= 0:
        raise DataLoadError("ideal_cycle_s и active_cavities должны быть больше нуля.")
    ideal_per_piece = ideal_cycle_s / cavities                     # с на изделие
    theoretical_max = planned_s / ideal_per_piece                  # макс. изделий за плановое время

    stop_min = _minutes_in(states, "STOP", t0, t1)
    unknown_min = _minutes_in(states, "NO_SIGNAL", t0, t1)
    known_planned_min = max(planned_min - unknown_min, 0.0)
    run_min = max(planned_min - stop_min - unknown_min, 0.0)
    coverage = known_planned_min / planned_min

    # перекрёстная проверка: сумма RUN из журнала должна сходиться с «план − простои»
    run_from_log = _minutes_in(states, "RUN", t0, t1)
    if abs(run_from_log - run_min) > 0.5:
        notes.append(f"Сверка: RUN в журнале = {run_from_log:.1f} мин, план − простои = {run_min:.1f} мин. "
                     "Для расчёта взято «план − простои» (как в Гайде).")

    # --- выпуск и качество ---
    q = data.for_shift("quality", machine_id, shift_id)
    produced = rejected = good = None
    scope = "whole_shift"
    if not q.empty:
        qr = q.iloc[0]
        produced, rejected = float(qr["produced"]), float(qr["rejected"])
        scope = str(qr["scope"]).strip()
        if rejected > produced:
            raise DataLoadError("В quality.csv брак больше выпуска — данные некорректны.")
        good = produced - rejected
    else:
        cyc = data.for_shift("cycles", machine_id, shift_id)
        if not cyc.empty:
            produced = float(cyc["produced"].sum())
            notes.append("quality.csv не найден: выпуск взят из cycles.csv, брак неизвестен — качество не рассчитано.")
        else:
            notes.append("Нет ни quality.csv, ни cycles.csv — выпуск неизвестен.")
    if scope == "observed_cycles_only":
        notes.append("Выпуск и брак даны только по зарегистрированным циклам.")

    target = float(row["target_good"])
    shortfall = None if good is None else max(target - good, 0.0)

    # --- составляющие OEE ---
    a = p = qq = oee = None
    complete = unknown_min <= 1e-9
    if not complete:
        notes.append(f"Связь с станком потеряна на {unknown_min:.0f} мин: A, P и OEE не рассчитываются, "
                     f"данными покрыто {coverage * 100:.1f} % планового времени.")
    if complete and run_min > 0:
        a = availability(run_min * 60, planned_s)
        if produced is not None:
            p = performance(produced, ideal_per_piece, run_min * 60)
        if good is not None and produced:
            qq = quality(good, produced)
    elif complete:
        notes.append("Станок не работал в плановое время: P и Q не определены.")
    if unknown_min > 0 and produced:
        qq = quality(good, produced) if good is not None else None   # Q не зависит от потери связи

    if a is not None and p is not None and qq is not None:
        oee = oee_value(a, p, qq)
        if p > 1.0:
            notes.append("Производительность выше 100 % — проверьте ideal_cycle_s и число гнёзд.")

    # --- потери в минутах плана (водопад): план = годные + брак + скорость + простои ---
    l_stop = l_speed = l_q = v = None
    if oee is not None:
        v = good * ideal_per_piece / 60.0
        l_q = rejected * ideal_per_piece / 60.0
        l_speed = run_min - produced * ideal_per_piece / 60.0
        l_stop = stop_min

    return OEEResult(
        machine_id=machine_id, shift_id=shift_id,
        product=str(row.get("product", "")),
        planned_min=planned_min, run_min=run_min, stop_min=stop_min,
        unknown_min=unknown_min, coverage_pct=coverage * 100,
        ideal_cycle_s=ideal_cycle_s, cavities=cavities, ideal_s_per_piece=ideal_per_piece,
        produced=produced, rejected=rejected, good=good,
        target_good=target, shortfall=shortfall, theoretical_max=theoretical_max,
        availability=a, performance=p, quality=qq, oee=oee,
        loss_stops_min=l_stop, loss_speed_min=l_speed, loss_quality_min=l_q, value_min=v,
        quality_scope=scope, notes=notes,
    )


# ---------------------------------------------------------------- самопроверка
def run_control_check(data_dir: Path | str | None = None) -> OEEResult:
    """Контрольный расчёт: S01 / TPA-01 обязан дать A=88,889 %, P=90 %, Q=95 %, OEE=76 %.
    Бросает AssertionError, если число не совпало."""
    folder = Path(data_dir) if data_dir else DATA_DIR / "basic"
    res = compute_shift_oee(load_data(folder), CONTROL_MACHINE_ID, CONTROL_SHIFT_ID)
    got = (res.oee or 0) * 100
    assert abs(got - CONTROL_OEE_PCT) < CHECK_TOLERANCE_PCT, \
        f"OEE S01 = {got:.6f} %, ожидалось {CONTROL_OEE_PCT} %"
    assert abs(res.availability * 100 - 88.8889) < 1e-3
    assert abs(res.performance * 100 - 90.0) < 1e-6
    assert abs(res.quality * 100 - 95.0) < 1e-6
    assert abs(res.stop_min - 50.0) < 1e-9
    return res


if __name__ == "__main__":
    try:
        r = run_control_check(sys.argv[1] if len(sys.argv) > 1 else None)
    except (AssertionError, DataLoadError) as exc:
        print(f"[ОШИБКА] {exc}")
        sys.exit(1)
    print(f"Смена {r.shift_id} ({r.machine_id}): плановое время {r.planned_min:.0f} мин, "
          f"работа {r.run_min:.0f} мин, простои {r.stop_min:.0f} мин")
    print(f"  Доступность      {r.availability * 100:.4f} %")
    print(f"  Производительность {r.performance * 100:.4f} %")
    print(f"  Качество         {r.quality * 100:.4f} %")
    print(f"  OEE              {r.oee * 100:.4f} %   <- контроль 76 % ПРОЙДЕН")
    print(f"  План {r.target_good:.0f}, годных {r.good:.0f}, недовыпуск {r.shortfall:.0f}, брак {r.rejected:.0f}")
