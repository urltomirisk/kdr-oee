"""Генератор учебного набора «Демо» с заранее известными ответами.

Нужен, чтобы проверить загрузку новых данных: ответы (план, простои, A, P, Q, OEE) здесь выписаны вручную
по формулам из задания и сравниваются с тем, что считает программа (tests/test_demo_dataset.py).

Запуск: python tools/make_demo_data.py   (создаёт data/demo/*.csv)
"""
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=5))
OUT = Path(__file__).resolve().parents[1] / "data" / "demo"


def t(day: int, hm: str) -> datetime:
    h, m = map(int, hm.split(":"))
    return datetime(2026, 11, day, h, m, tzinfo=TZ)


def iso(d: datetime) -> str:
    return d.isoformat()


# Описание смен: состояния (начало, конец, состояние), перерыв, изделие и параметры станка
SHIFTS = [
    # S21: чистая смена. Простой 20 мин (нет сырья), перерыв 30 мин. План 450 мин.
    dict(m="TPA-01", s="S21", day=10, product="Корпус", ideal=30, cav=2, target=1500, produced_cycles=(30, 40),
         states=[("08:00", "10:00", "RUN"), ("10:00", "10:20", "STOP"), ("10:20", "12:00", "RUN"),
                 ("12:00", "12:30", "BREAK"), ("12:30", "16:00", "RUN")],
         rejected=60,
         msgs=[("S21-A0", "10:00", "Подача гранулята прервана")],
         notes=[("S21-N0", "10:01", "10:20", "Гранулят закончился, ждали машину со склада.")]),
    # S22: потеря связи 11:00-12:00 (60 мин) и два простоя с разными текстами (одно противоречие).
    dict(m="TPA-02", s="S22", day=10, product="Крышка", ideal=24, cav=4, target=3650, produced_cycles=(24, 24),
         states=[("08:00", "09:30", "RUN"), ("09:30", "09:45", "STOP"), ("09:45", "11:00", "RUN"),
                 ("11:00", "12:00", "NO_SIGNAL"), ("12:00", "12:30", "BREAK"), ("12:30", "14:00", "RUN"),
                 ("14:00", "14:20", "STOP"), ("14:20", "16:00", "RUN")],
         rejected=120,
         msgs=[("S22-A0", "09:30", "Перегрев цилиндра, авария"), ("S22-A1", "14:00", "Цикл остановлен")],
         notes=[("S22-N0", "09:31", "09:45", "Меняли гранулят, ждали сырьё."),
                ("S22-N1", "14:01", "14:20", "Заело выталкиватели, разбирали узел.")]),
    # S23: серия медленных циклов (45 с вместо 30) 13:00-13:40 и простой на переналадку 25 мин.
    dict(m="TPA-01", s="S23", day=11, product="Корпус", ideal=30, cav=2, target=1500, produced_cycles=(30, 30),
         slow=("13:00", "13:40", 45),
         states=[("08:00", "11:00", "RUN"), ("11:00", "11:25", "STOP"), ("11:25", "12:00", "RUN"),
                 ("12:00", "12:30", "BREAK"), ("12:30", "16:00", "RUN")],
         rejected=50,
         msgs=[("S23-A0", "11:00", "Режим ручной наладки")],
         notes=[("S23-N0", "11:01", "11:25", "Наладчик выставлял режимы под новое изделие.")]),
]


def minutes(a: str, b: str) -> float:
    return (t(1, b) - t(1, a)).total_seconds() / 60


def build() -> dict:
    """Пишет CSV и возвращает ожидаемые значения, посчитанные вручную (не через код программы)."""
    OUT.mkdir(parents=True, exist_ok=True)
    rows = {k: [] for k in ("shifts", "states", "cycles", "messages", "notes", "planned_breaks", "quality")}
    expected = {}
    for sh in SHIFTS:
        d = sh["day"]
        stop = sum(minutes(a, b) for a, b, st in sh["states"] if st == "STOP")
        nosig = sum(minutes(a, b) for a, b, st in sh["states"] if st == "NO_SIGNAL")
        brk = sum(minutes(a, b) for a, b, st in sh["states"] if st == "BREAK")
        planned = minutes("08:00", "16:00") - brk
        rows["shifts"].append([sh["m"], sh["s"], sh["product"], iso(t(d, "08:00")), iso(t(d, "16:00")),
                               int(planned * 60), sh["ideal"], sh["cav"], sh["target"]])
        for i, (a, b, st) in enumerate(sh["states"]):
            rows["states"].append([sh["m"], sh["s"], f"{sh['s']}-{st[0]}{i}", iso(t(d, a)), iso(t(d, b)), st])
            if st == "BREAK":
                rows["planned_breaks"].append([sh["m"], sh["s"], iso(t(d, a)), iso(t(d, b))])
        # циклы: идут только в состоянии RUN; медленная серия задаётся отдельно
        n = 0
        for a, b, st in sh["states"]:
            if st != "RUN":
                continue
            cur, end = t(d, a), t(d, b)
            while True:
                dur = sh["produced_cycles"][n % 2]
                if "slow" in sh and t(d, sh["slow"][0]) <= cur < t(d, sh["slow"][1]):
                    dur = sh["slow"][2]
                if cur + timedelta(seconds=dur) > end:
                    break
                cur += timedelta(seconds=dur)
                n += 1
                rows["cycles"].append([sh["m"], sh["s"], n, iso(cur), dur, sh["cav"]])
        produced = n * sh["cav"]
        for rid, hm, text in sh["msgs"]:
            rows["messages"].append([sh["m"], sh["s"], rid, iso(t(d, hm) + timedelta(seconds=7)), text])
        for rid, a, b, text in sh["notes"]:
            rows["notes"].append([sh["m"], sh["s"], rid, iso(t(d, a)), iso(t(d, b)), text])
        rows["quality"].append([sh["m"], sh["s"], "whole_shift", produced, sh["rejected"]])
        # ожидаемые значения по формулам задания
        run = planned - stop - nosig
        good = produced - sh["rejected"]
        ideal_pieces = run * 60 / (sh["ideal"] / sh["cav"])
        exp = dict(planned=planned, stop=stop, run=run, produced=produced, good=good,
                   shortfall=max(sh["target"] - good, 0), complete=nosig == 0)
        if nosig == 0:
            exp.update(A=run / planned, P=produced / ideal_pieces, Q=good / produced)
            exp["OEE"] = exp["A"] * exp["P"] * exp["Q"]
        expected[(sh["m"], sh["s"])] = exp
    heads = {
        "shifts": "machine_id,shift_id,product,start,end,planned_seconds,ideal_cycle_s,active_cavities,target_good",
        "states": "machine_id,shift_id,record_id,start,end,state",
        "cycles": "machine_id,shift_id,cycle_no,end,duration_s,produced",
        "messages": "machine_id,shift_id,record_id,time,message",
        "notes": "machine_id,shift_id,record_id,start,end,comment",
        "planned_breaks": "machine_id,shift_id,start,end",
        "quality": "machine_id,shift_id,scope,produced,rejected",
    }
    for name, data in rows.items():
        with open(OUT / f"{name}.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(heads[name].split(","))
            w.writerows(data)
    return expected


if __name__ == "__main__":
    for k, v in build().items():
        print(k, {a: round(b, 4) if isinstance(b, float) else b for a, b in v.items()})
