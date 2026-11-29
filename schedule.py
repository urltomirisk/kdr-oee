"""Расписание смен: кто, когда и на каком станке работает.

Менеджер или администратор назначают сотрудников на смены (вкладка «Смены»),
каждый сотрудник видит своё расписание на неделю и месяц в личном кабинете.
Хранится в той же SQLite-базе, что и пользователи. Один сотрудник — одна смена в день.
"""
from __future__ import annotations

import calendar
from contextlib import closing
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

import pandas as pd

import auth
from config import LOCAL_TZ

SHIFTS: Dict[int, dict] = {
    1: {"name": "Смена 1", "time": "08:00–16:00", "start": 8},
    2: {"name": "Смена 2", "time": "16:00–00:00", "start": 16},
    3: {"name": "Смена 3", "time": "00:00–08:00", "start": 0},
}
MACHINES = ["TPA-01", "TPA-02"]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
          "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]


class ScheduleError(Exception):
    pass


def init_schedule(seed: bool = True) -> None:
    """Создаёт таблицу и, если она пуста, заполняет демонстрационное расписание на ~6 недель."""
    auth.init_db()
    with closing(auth._conn()) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS assignments("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, work_date TEXT NOT NULL, shift_no INTEGER NOT NULL, "
            "username TEXT NOT NULL, machine_id TEXT NOT NULL, created_by TEXT, created_ts TEXT, "
            "UNIQUE(work_date, username))")
        c.commit()
        empty = c.execute("SELECT COUNT(*) FROM assignments").fetchone()[0] == 0
    if seed and empty:
        _seed_demo()


def _seed_demo() -> None:
    """Операторы и мастер по очереди на трёх сменах, воскресенье — выходной."""
    staff = [u for u in auth.list_users() if u["role"] in ("operator", "master")]
    if not staff:
        return
    today = datetime.now(LOCAL_TZ).date()
    monday = today - timedelta(days=today.weekday())
    rows = []
    for w in range(-1, 5):
        for d in range(6):
            day = monday + timedelta(days=w * 7 + d)
            for i, u in enumerate(staff):
                shift = ((d // 2 + w + i) % 3) + 1
                rows.append((day.isoformat(), shift, u["username"], MACHINES[i % len(MACHINES)], "system"))
    with closing(auth._conn()) as c:
        c.executemany(
            "INSERT OR IGNORE INTO assignments(work_date,shift_no,username,machine_id,created_by,created_ts) "
            "VALUES(?,?,?,?,?,?)", [(*r, auth.now_iso()) for r in rows])
        c.commit()


def _d(x) -> str:
    return x.isoformat() if isinstance(x, (date, datetime)) else str(x)


def assign(usernames: List[str], start: date, end: date, shift_no: int, machine_id: str,
           by: Optional[dict] = None) -> int:
    """Назначает сотрудников на смену в каждый день периода (повторное назначение заменяет прежнее)."""
    if not usernames:
        raise ScheduleError("Выберите хотя бы одного сотрудника.")
    if shift_no not in SHIFTS:
        raise ScheduleError("Неизвестная смена.")
    if machine_id not in MACHINES:
        raise ScheduleError("Неизвестный станок.")
    if end < start:
        raise ScheduleError("Дата окончания раньше даты начала.")
    if (end - start).days > 92:
        raise ScheduleError("Период не больше трёх месяцев за один раз.")
    n, day = 0, start
    with closing(auth._conn()) as c:
        while day <= end:
            for u in usernames:
                c.execute(
                    "INSERT INTO assignments(work_date,shift_no,username,machine_id,created_by,created_ts) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(work_date,username) DO UPDATE SET "
                    "shift_no=excluded.shift_no, machine_id=excluded.machine_id, "
                    "created_by=excluded.created_by, created_ts=excluded.created_ts",
                    (_d(day), shift_no, u, machine_id, (by or {}).get("username", ""), auth.now_iso()))
                n += 1
            day += timedelta(days=1)
        c.commit()
    if by:
        auth.log_action(by, "shift_assigned", details={
            "info": f"{', '.join(usernames)}: {SHIFTS[shift_no]['name']}, {machine_id}, {_d(start)} — {_d(end)}"})
    return n


def unassign(username: str, start: date, end: Optional[date] = None, by: Optional[dict] = None) -> int:
    end = end or start
    with closing(auth._conn()) as c:
        cur = c.execute("DELETE FROM assignments WHERE username=? AND work_date BETWEEN ? AND ?",
                        (username, _d(start), _d(end)))
        c.commit()
        n = cur.rowcount
    if by and n:
        auth.log_action(by, "shift_unassigned", details={"info": f"{username}: {_d(start)} — {_d(end)}"})
    return n


def list_assignments(start: date, end: date, username: Optional[str] = None) -> pd.DataFrame:
    q = "SELECT work_date, shift_no, username, machine_id FROM assignments WHERE work_date BETWEEN ? AND ?"
    args: list = [_d(start), _d(end)]
    if username:
        q += " AND username=?"
        args.append(username)
    with closing(auth._conn()) as c:
        rows = c.execute(q + " ORDER BY work_date, shift_no", args).fetchall()
    return pd.DataFrame([dict(r) for r in rows], columns=["work_date", "shift_no", "username", "machine_id"])


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_grid(start: date, users: List[dict]) -> pd.DataFrame:
    """Сетка «сотрудники × 7 дней»: в ячейке номер смены и станок, пусто — выходной."""
    days = [start + timedelta(days=i) for i in range(7)]
    df = list_assignments(days[0], days[-1])
    cell = {(r.username, r.work_date): f"{SHIFTS[int(r.shift_no)]['name'][-1]} · {r.machine_id}" for r in df.itertuples()}
    rows = []
    for u in users:
        who = f"{auth.short_name(u['full_name'])} ({auth.ROLES.get(u['role'], '')})"
        row = {"Сотрудник": who}
        for d in days:
            row[f"{WEEKDAYS[d.weekday()]} {d.day:02d}.{d.month:02d}"] = cell.get((u["username"], d.isoformat()), "—")
        rows.append(row)
    return pd.DataFrame(rows)


def coverage(start: date) -> pd.DataFrame:
    """Сколько человек стоит на каждой смене в каждый день недели (видно «дыры»)."""
    days = [start + timedelta(days=i) for i in range(7)]
    df = list_assignments(days[0], days[-1])
    rows = []
    for no, info in SHIFTS.items():
        row = {"Смена": f"{info['name']} ({info['time']})"}
        for d in days:
            row[f"{WEEKDAYS[d.weekday()]} {d.day:02d}.{d.month:02d}"] = int(
                ((df["work_date"] == d.isoformat()) & (df["shift_no"] == no)).sum()) if len(df) else 0
        rows.append(row)
    return pd.DataFrame(rows)


def my_schedule(username: str, start: date, end: date) -> pd.DataFrame:
    df = list_assignments(start, end, username)
    if df.empty:
        return pd.DataFrame(columns=["Дата", "День", "Смена", "Время", "Станок"])
    out = []
    for r in df.itertuples():
        d = date.fromisoformat(r.work_date)
        info = SHIFTS[int(r.shift_no)]
        out.append({"Дата": d.strftime("%d.%m.%Y"), "День": WEEKDAYS[d.weekday()],
                    "Смена": info["name"], "Время": info["time"], "Станок": r.machine_id})
    return pd.DataFrame(out)


def next_shift(username: str, today: Optional[date] = None) -> Optional[dict]:
    today = today or datetime.now(LOCAL_TZ).date()
    df = list_assignments(today, today + timedelta(days=60), username)
    if df.empty:
        return None
    r = df.iloc[0]
    d = date.fromisoformat(r["work_date"])
    info = SHIFTS[int(r["shift_no"])]
    return {"date": d, "shift_no": int(r["shift_no"]), "name": info["name"], "time": info["time"],
            "machine_id": r["machine_id"], "is_today": d == today}


def month_calendar_html(username: str, year: int, month: int, today: Optional[date] = None) -> str:
    """Календарь месяца: в каждой ячейке смена и станок. Цвета не зависят от темы."""
    today = today or datetime.now(LOCAL_TZ).date()
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    df = list_assignments(first, last, username)
    by_day = {r.work_date: r for r in df.itertuples()}
    head = "".join(f"<div class='cal-h'>{w}</div>" for w in WEEKDAYS)
    cells = "".join("<div class='cal-c cal-e'></div>" for _ in range(first.weekday()))
    for n in range(1, last.day + 1):
        d = date(year, month, n)
        a = by_day.get(d.isoformat())
        cls = "cal-c" + (" cal-today" if d == today else "")
        if a:
            s = int(a.shift_no)
            body = f"<span class='cal-s s{s}'>{SHIFTS[s]['name']}</span><span class='cal-m'>{a.machine_id}</span>"
        else:
            body = "<span class='cal-off'>выходной</span>"
        cells += f"<div class='{cls}'><b>{n}</b>{body}</div>"
    return f"<div class='cal'>{head}{cells}</div>"
