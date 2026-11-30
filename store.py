"""Хранилище в базе данных (SQLite): история станков, наборы данных, настройки станков.

Раньше смены читались только из CSV-папок, а загруженные файлы жили во временной папке и пропадали.
Теперь загруженные CSV проверяются и импортируются в таблицы базы (hist_shifts, hist_states, hist_messages,
hist_notes, hist_cycles, hist_quality, hist_planned_breaks); каждая строка помечена идентификатором набора
данных (dataset_id). Расчёты читают эти таблицы и получают ровно те же данные, что и из CSV.

Рядом лежат справочник наборов (datasets) и настройки станков (machines: цена изделия, смен в сутки,
рабочих дней в неделю): у каждого станка они свои.

База та же, что у пользователей и журнала (app_data/app.db, переменная KDR_DB_PATH). При росте объёма
SQLite заменяется на PostgreSQL заменой функции подключения: SQL здесь стандартный.
"""
from __future__ import annotations

import os
import re
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

import auth
from config import LOCAL_TZ
from data_loader import SPECS, DataLoadError, ShiftData, load_data
from fleet import fleet_losses

TABLES = list(SPECS)                      # shifts, states, quality, messages, notes, cycles, planned_breaks
DEFAULT_PRICE = 500.0
DEFAULT_SHIFTS_PER_DAY = 3.0
DEFAULT_DAYS_PER_WEEK = 7.0


class StoreError(Exception):
    """Ошибка работы с хранилищем. Текст безопасно показывать пользователю."""


def _conn():
    return auth._conn()


_INITED: set = set()


def init_store() -> None:
    """Создаёт справочные таблицы (история создаётся при первом импорте). Повторные вызовы дёшевы."""
    key = str(auth.db_path())
    if key in _INITED and auth.db_path().exists():
        return
    auth.init_db()
    with closing(_conn()) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS datasets(
            id TEXT PRIMARY KEY, title TEXT NOT NULL, shifts INTEGER DEFAULT 0, machines TEXT DEFAULT '',
            date_from TEXT DEFAULT '', date_to TEXT DEFAULT '', builtin INTEGER DEFAULT 0,
            uploaded_by TEXT DEFAULT '', created_ts TEXT, updated_ts TEXT);
        CREATE TABLE IF NOT EXISTS machines(
            machine_id TEXT PRIMARY KEY, product TEXT DEFAULT '', unit_price REAL, shifts_per_day REAL,
            days_per_week REAL, updated_by TEXT DEFAULT '', updated_ts TEXT, interface TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS decisions(
            dataset_id TEXT NOT NULL DEFAULT '', machine_id TEXT NOT NULL, shift_id TEXT NOT NULL,
            stop_id TEXT NOT NULL, category TEXT NOT NULL, ai_category TEXT, status TEXT, detail TEXT DEFAULT '',
            by_user TEXT DEFAULT '', by_name TEXT DEFAULT '', by_role TEXT DEFAULT '', ts TEXT,
            PRIMARY KEY(dataset_id, machine_id, shift_id, stop_id));
        -- Calculated shift results: computed once on import, afterwards only read.
        -- The (dataset, machine, shift) key prevents duplicates: re-import replaces the row.
        CREATE TABLE IF NOT EXISTS shift_results(
            dataset_id TEXT NOT NULL, machine_id TEXT NOT NULL, shift_id TEXT NOT NULL, product TEXT, start TEXT,
            oee REAL, complete INTEGER, pcs_stops REAL, pcs_speed REAL, pcs_quality REAL, good REAL, target REAL,
            computed_ts TEXT, availability REAL, performance REAL, quality_rate REAL, PRIMARY KEY(dataset_id, machine_id, shift_id));
        -- Service marks (e.g. when the last automatic purge ran).
        CREATE TABLE IF NOT EXISTS maintenance(key TEXT PRIMARY KEY, value TEXT);
        """)
        # База, созданная старой версией: добавляем новые столбцы (данные не теряются).
        _ensure_columns(c, "shift_results", ["availability", "performance", "quality_rate"])
        _ensure_columns(c, "machines", ["interface"])
        c.commit()
    _INITED.add(key)


# ------------------------------------------------------------------ наборы данных
def slugify(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.strip().lower().translate(
        str.maketrans("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "abvgdeezzijklmnoprstufhccss_y_eua")))
    return s.strip("-")[:40] or "dataset"


def list_datasets() -> pd.DataFrame:
    with closing(_conn()) as c:
        rows = c.execute("SELECT * FROM datasets ORDER BY builtin DESC, created_ts").fetchall()
    return pd.DataFrame([dict(r) for r in rows],
                        columns=["id", "title", "shifts", "machines", "date_from", "date_to", "builtin",
                                 "uploaded_by", "created_ts", "updated_ts"])


def dataset_version(dataset_id: str) -> str:
    """Метка последнего изменения набора (для сброса кэша расчётов)."""
    with closing(_conn()) as c:
        r = c.execute("SELECT updated_ts FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    return r["updated_ts"] if r else ""


def _iso(series: pd.Series) -> pd.Series:
    return series.map(lambda t: t.isoformat() if pd.notna(t) else None)


def _table_exists(c, name: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _ensure_columns(c, table: str, cols: List[str]) -> None:
    have = {r[1] for r in c.execute(f'PRAGMA table_info("{table}")')}
    for col in cols:
        if col not in have:
            c.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}"')


def import_data(data: ShiftData, dataset_id: str, title: str, by: str = "", mode: str = "replace",
                builtin: bool = False) -> dict:
    """Записывает уже проверенные данные в базу.

    mode="replace" — набор целиком заменяется; mode="append" — добавляются новые смены, а смены с теми же
    (станок, смена) обновляются (повторная загрузка той же смены не плодит дубликатов).
    """
    if mode not in ("replace", "append"):
        raise StoreError("Неизвестный режим загрузки.")
    shifts = data["shifts"]
    pairs = list(zip(shifts["machine_id"], shifts["shift_id"]))
    with closing(_conn()) as c:
        try:
            for name in TABLES:
                tbl = f"hist_{name}"
                df = data[name].copy()
                exists = _table_exists(c, tbl)
                if exists:
                    if mode == "replace":
                        c.execute(f'DELETE FROM "{tbl}" WHERE dataset_id=?', (dataset_id,))
                    else:
                        c.executemany(f'DELETE FROM "{tbl}" WHERE dataset_id=? AND machine_id=? AND shift_id=?',
                                      [(dataset_id, m, s) for m, s in pairs])
                if df.empty:
                    continue
                for col in SPECS[name].datetime_cols:
                    df[col] = _iso(df[col])
                df.insert(0, "dataset_id", dataset_id)
                if exists:
                    _ensure_columns(c, tbl, list(df.columns))
                df.to_sql(tbl, c, if_exists="append", index=False)
            _save_results(c, dataset_id, fleet_losses(data), pairs)
            now = auth.now_iso()
            cur = c.execute("SELECT COUNT(*) FROM hist_shifts WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
            allsh = pd.read_sql_query("SELECT machine_id, start FROM hist_shifts WHERE dataset_id=?", c,
                                      params=(dataset_id,))
            machines = sorted(set(allsh["machine_id"]))
            starts = pd.to_datetime(allsh["start"], utc=True).dt.tz_convert(LOCAL_TZ)
            c.execute("""INSERT INTO datasets(id,title,shifts,machines,date_from,date_to,builtin,uploaded_by,created_ts,updated_ts)
                         VALUES(?,?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(id) DO UPDATE SET title=excluded.title, shifts=excluded.shifts,
                         machines=excluded.machines, date_from=excluded.date_from, date_to=excluded.date_to,
                         updated_ts=excluded.updated_ts""",
                      (dataset_id, title, int(cur), ", ".join(machines), starts.min().strftime("%d.%m.%Y"),
                       starts.max().strftime("%d.%m.%Y"), int(builtin), by, now, now))
            prod = shifts.groupby("machine_id")["product"].first().to_dict() if "product" in shifts.columns else {}
            for m in machines:
                c.execute("INSERT OR IGNORE INTO machines(machine_id, product, unit_price, shifts_per_day, days_per_week) "
                          "VALUES(?,?,?,?,?)", (m, str(prod.get(m, "")), None, None, None))
                if prod.get(m):
                    c.execute("UPDATE machines SET product=? WHERE machine_id=? AND (product IS NULL OR product='')",
                              (str(prod[m]), m))
            c.commit()
        except Exception:
            c.rollback()
            raise
    return {"dataset_id": dataset_id, "shifts_added": len(pairs), "shifts_total": int(cur), "machines": machines,
            "warnings": list(data.warnings)}


def import_folder(folder: str | Path, dataset_id: str, title: str, by: str = "", mode: str = "replace",
                  builtin: bool = False) -> dict:
    """Читает CSV из папки (с проверкой колонок) и импортирует в базу. Бросает DataLoadError."""
    return import_data(load_data(folder), dataset_id, title, by, mode, builtin)


def import_uploads(files: Dict[str, bytes], dataset_id: str, title: str, by: str = "", mode: str = "replace") -> dict:
    """files: {имя_файла: содержимое}. Сохраняет во временную папку, проверяет и импортирует."""
    csvs = {Path(n).name.lower(): b for n, b in files.items() if n.lower().endswith(".csv")}
    if "shifts.csv" not in csvs or "states.csv" not in csvs:
        raise DataLoadError("Нужны как минимум файлы shifts.csv и states.csv. Остальные (messages, notes, quality, "
                            "cycles, planned_breaks) желательны: без них часть анализа недоступна.")
    with tempfile.TemporaryDirectory() as tmp:
        for n, b in csvs.items():
            (Path(tmp) / n).write_bytes(b)
        return import_folder(tmp, dataset_id, title, by, mode)


def delete_dataset(dataset_id: str) -> None:
    with closing(_conn()) as c:
        if c.execute("SELECT builtin FROM datasets WHERE id=?", (dataset_id,)).fetchone() is None:
            raise StoreError("Набор не найден.")
        for name in TABLES:
            if _table_exists(c, f"hist_{name}"):
                c.execute(f'DELETE FROM "hist_{name}" WHERE dataset_id=?', (dataset_id,))
        c.execute("DELETE FROM decisions WHERE dataset_id=?", (dataset_id,))
        c.execute("DELETE FROM shift_results WHERE dataset_id=?", (dataset_id,))
        c.execute("DELETE FROM datasets WHERE id=?", (dataset_id,))
        c.commit()


# ------------------------------------------------------------------ готовые результаты расчёта
RESULT_COLUMNS = ["machine_id", "shift_id", "product", "start", "oee", "complete", "stops", "speed", "quality",
                  "good", "target", "availability", "performance", "quality_rate"]


def _save_results(c, dataset_id: str, losses: pd.DataFrame, pairs) -> None:
    """Записывает результаты расчёта смен. Старые строки тех же смен удаляются: дубликатов не бывает."""
    c.executemany("DELETE FROM shift_results WHERE dataset_id=? AND machine_id=? AND shift_id=?",
                  [(dataset_id, m, s) for m, s in pairs])
    now = auth.now_iso()
    rows = []
    for r in losses.itertuples(index=False):
        f = lambda v: None if pd.isna(v) else float(v)          # noqa: E731  (None вместо NaN)
        rows.append((dataset_id, r.machine_id, r.shift_id, r.product,
                     r.start.isoformat() if pd.notna(r.start) else None, f(r.oee), int(bool(r.complete)),
                     f(r.stops), f(r.speed), f(r.quality), f(r.good), f(r.target), now,
                     f(r.availability), f(r.performance), f(r.quality_rate)))
    c.executemany("INSERT OR REPLACE INTO shift_results(dataset_id,machine_id,shift_id,product,start,oee,complete,"
                  "pcs_stops,pcs_speed,pcs_quality,good,target,computed_ts,availability,performance,quality_rate) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def load_results(dataset_id: str) -> pd.DataFrame:
    """Готовые результаты по сменам набора (формат fleet.fleet_losses). Читаются из базы, а не пересчитываются.

    Если в базе их ещё нет (набор загружен старой версией), один раз считаются и сохраняются.
    """
    def _read() -> pd.DataFrame:
        with closing(_conn()) as c:
            return pd.read_sql_query(
                "SELECT machine_id, shift_id, product, start, oee, complete, pcs_stops AS stops, pcs_speed AS speed, "
                "pcs_quality AS quality, good, target, availability, performance, quality_rate "
                "FROM shift_results WHERE dataset_id=? ORDER BY start",
                c, params=(dataset_id,))
    df = _read()
    # пусто, либо результаты посчитаны старой версией (нет доли доступности у полных смен): считаем заново
    if df.empty or (df["complete"].astype(bool) & df["availability"].isna()).any():
        data = load_dataset(dataset_id)
        shifts = data["shifts"]
        with closing(_conn()) as c:
            _save_results(c, dataset_id, fleet_losses(data), list(zip(shifts["machine_id"], shifts["shift_id"])))
            c.commit()
        df = _read()
    df["start"] = pd.to_datetime(df["start"], utc=True).dt.tz_convert(LOCAL_TZ)
    df["complete"] = df["complete"].astype(bool)
    return df[RESULT_COLUMNS].reset_index(drop=True)


# ------------------------------------------------------------------ автоочистка старых данных
DEFAULT_RETENTION_MONTHS = 12
PURGE_EVERY_DAYS = 30


def retention_months() -> int:
    """Сколько месяцев хранить загруженную историю (0 — не удалять). Меняется переменной KDR_RETENTION_MONTHS."""
    try:
        return max(0, int(os.getenv("KDR_RETENTION_MONTHS", DEFAULT_RETENTION_MONTHS)))
    except ValueError:
        return DEFAULT_RETENTION_MONTHS


def purge_old(months: Optional[int] = None, now: Optional[datetime] = None) -> dict:
    """Удаляет смены старше срока хранения (вместе с расчётами и причинами) и старые записи журнала.

    Встроенные наборы (data/) не трогаются. Наборы, в которых не осталось смен, удаляются.
    """
    months = retention_months() if months is None else months
    result = {"shifts": 0, "datasets": 0, "audit": 0}
    if months <= 0:
        return result
    now = now or datetime.now(LOCAL_TZ)
    limit = now - timedelta(days=30 * months)
    with closing(_conn()) as c:
        try:
            for d in c.execute("SELECT id FROM datasets WHERE builtin=0").fetchall():
                ds = d["id"]
                sh = pd.read_sql_query("SELECT machine_id, shift_id, start FROM hist_shifts WHERE dataset_id=?", c,
                                       params=(ds,))
                if sh.empty:
                    continue
                old = sh[pd.to_datetime(sh["start"], utc=True).dt.tz_convert(LOCAL_TZ) < limit]
                if old.empty:
                    continue
                pairs = list(zip(old["machine_id"], old["shift_id"]))
                for name in TABLES:
                    if _table_exists(c, f"hist_{name}"):
                        c.executemany(f'DELETE FROM "hist_{name}" WHERE dataset_id=? AND machine_id=? AND shift_id=?',
                                      [(ds, m, s) for m, s in pairs])
                for tbl in ("decisions", "shift_results"):
                    c.executemany(f"DELETE FROM {tbl} WHERE dataset_id=? AND machine_id=? AND shift_id=?",
                                  [(ds, m, s) for m, s in pairs])
                result["shifts"] += len(pairs)
                left = pd.read_sql_query("SELECT machine_id, start FROM hist_shifts WHERE dataset_id=?", c, params=(ds,))
                if left.empty:
                    c.execute("DELETE FROM datasets WHERE id=?", (ds,))
                    result["datasets"] += 1
                else:
                    st_ = pd.to_datetime(left["start"], utc=True).dt.tz_convert(LOCAL_TZ)
                    c.execute("UPDATE datasets SET shifts=?, machines=?, date_from=?, date_to=?, updated_ts=? WHERE id=?",
                              (len(left), ", ".join(sorted(set(left["machine_id"]))), st_.min().strftime("%d.%m.%Y"),
                               st_.max().strftime("%d.%m.%Y"), auth.now_iso(), ds))
            cur = c.execute("DELETE FROM audit WHERE ts < ?", (limit.isoformat(timespec="seconds"),))
            result["audit"] = cur.rowcount
            c.commit()
        except Exception:
            c.rollback()
            raise
    return result


def run_monthly_purge(now: Optional[datetime] = None) -> Optional[dict]:
    """Запускает автоочистку, если с прошлой прошло 30 дней (или её ещё не было). Иначе ничего не делает."""
    now = now or datetime.now(LOCAL_TZ)
    with closing(_conn()) as c:
        r = c.execute("SELECT value FROM maintenance WHERE key='last_purge'").fetchone()
    if r:
        try:
            if now - datetime.fromisoformat(r["value"]) < timedelta(days=PURGE_EVERY_DAYS):
                return None
        except ValueError:
            pass
    res = purge_old(now=now)
    with closing(_conn()) as c:
        c.execute("INSERT OR REPLACE INTO maintenance(key, value) VALUES('last_purge', ?)", (now.isoformat(timespec="seconds"),))
        c.commit()
    if res["shifts"] or res["audit"]:
        auth.log_action(None, "data_purged", details=res)
    return res


def last_purge() -> str:
    """Дата последней автоочистки (ISO) или пустая строка."""
    with closing(_conn()) as c:
        r = c.execute("SELECT value FROM maintenance WHERE key='last_purge'").fetchone()
    return r["value"] if r else ""


def load_dataset(dataset_id: str) -> ShiftData:
    """Собирает ShiftData из таблиц базы так же, как load_data собирает из CSV."""
    tables: Dict[str, pd.DataFrame] = {}
    with closing(_conn()) as c:
        if c.execute("SELECT 1 FROM datasets WHERE id=?", (dataset_id,)).fetchone() is None:
            raise DataLoadError(f"Набор данных «{dataset_id}» не найден в базе.")
        for name, spec in SPECS.items():
            tbl = f"hist_{name}"
            if not _table_exists(c, tbl):
                tables[name] = pd.DataFrame(columns=spec.required)
                continue
            df = pd.read_sql_query(f'SELECT * FROM "{tbl}" WHERE dataset_id=? ORDER BY rowid', c, params=(dataset_id,))
            df = df.drop(columns=["dataset_id"])
            for col in spec.datetime_cols:
                df[col] = pd.to_datetime(df[col], utc=True).dt.tz_convert(LOCAL_TZ)
            extra_empty = [c2 for c2 in df.columns if c2 not in spec.required and df[c2].isna().all()]
            df = df.drop(columns=extra_empty)               # столбцы, которых нет в этом наборе
            tables[name] = df.reset_index(drop=True)
    if tables["shifts"].empty:
        raise DataLoadError(f"В наборе «{dataset_id}» нет смен.")
    return ShiftData(source=Path(f"db:{dataset_id}"), tables=tables, warnings=[])


def ensure_builtin(root: Path, labels: Optional[Dict[str, str]] = None) -> None:
    """Однократно импортирует встроенные наборы из папки data/ (если их ещё нет в базе)."""
    from data_loader import discover_datasets
    labels = labels or {}
    with closing(_conn()) as c:
        have = {r["id"] for r in c.execute("SELECT id FROM datasets")}
    for name, folder in discover_datasets(root).items():
        if name in have:
            if name in labels:                       # встроенный набор, у которого название ещё равно имени папки
                with closing(_conn()) as c, c:
                    c.execute("UPDATE datasets SET title=? WHERE id=? AND builtin=1 AND title=id", (labels[name], name))
            continue
        try:
            import_folder(folder, name, labels.get(name, name), by="system", builtin=True)
        except DataLoadError:
            continue


# ------------------------------------------------------------------ настройки станков
def list_machines() -> pd.DataFrame:
    with closing(_conn()) as c:
        rows = c.execute("SELECT * FROM machines ORDER BY machine_id").fetchall()
    df = pd.DataFrame([dict(r) for r in rows], columns=["machine_id", "product", "unit_price", "shifts_per_day",
                                                         "days_per_week", "updated_by", "updated_ts", "interface"])
    df["interface"] = df["interface"].fillna("")
    df["is_default"] = df["updated_by"].fillna("") == ""
    df["unit_price"] = df["unit_price"].fillna(DEFAULT_PRICE)
    df["shifts_per_day"] = df["shifts_per_day"].fillna(DEFAULT_SHIFTS_PER_DAY)
    df["days_per_week"] = df["days_per_week"].fillna(DEFAULT_DAYS_PER_WEEK)
    return df


def get_machine(machine_id: str) -> dict:
    df = list_machines()
    row = df[df["machine_id"] == machine_id]
    if row.empty:
        return {"machine_id": machine_id, "product": "", "unit_price": DEFAULT_PRICE,
                "shifts_per_day": DEFAULT_SHIFTS_PER_DAY, "days_per_week": DEFAULT_DAYS_PER_WEEK, "is_default": True}
    return row.iloc[0].to_dict()


def save_machine(machine_id: str, unit_price: float, shifts_per_day: float, days_per_week: float,
                 by: str = "", interface: Optional[str] = None) -> None:
    """interface — как станок подключён к системе (OPC UA, EUROMAP 77, файл CSV…); None — не менять."""
    if unit_price < 0:
        raise StoreError("Цена изделия не может быть отрицательной.")
    if not 1 <= shifts_per_day <= 4:
        raise StoreError("Смен в сутки: от 1 до 4.")
    if not 1 <= days_per_week <= 7:
        raise StoreError("Рабочих дней в неделю: от 1 до 7.")
    with closing(_conn()) as c:
        c.execute("INSERT INTO machines(machine_id, unit_price, shifts_per_day, days_per_week, updated_by, updated_ts) "
                  "VALUES(?,?,?,?,?,?) ON CONFLICT(machine_id) DO UPDATE SET unit_price=excluded.unit_price, "
                  "shifts_per_day=excluded.shifts_per_day, days_per_week=excluded.days_per_week, "
                  "updated_by=excluded.updated_by, updated_ts=excluded.updated_ts",
                  (machine_id, float(unit_price), float(shifts_per_day), float(days_per_week), by or "user", auth.now_iso()))
        if interface is not None:
            c.execute("UPDATE machines SET interface=? WHERE machine_id=?", (interface.strip()[:60], machine_id))
        c.commit()
