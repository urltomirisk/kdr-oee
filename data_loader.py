"""Загрузка CSV организаторов с проверкой колонок и понятными ошибками.

Правила из README кейса:
* CSV в UTF-8 с BOM, разделитель — запятая;
* время с явным смещением (+05:00);
* таблицы соединяются по паре (machine_id, shift_id).
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from config import LOCAL_TZ

log = logging.getLogger(__name__)


class DataLoadError(Exception):
    """Ошибка чтения данных. Текст безопасно показывать пользователю."""


@dataclass(frozen=True)
class TableSpec:
    required: List[str]
    datetime_cols: List[str] = field(default_factory=list)
    numeric_cols: List[str] = field(default_factory=list)
    mandatory: bool = False  # без файла расчёт невозможен


KEYS = ["machine_id", "shift_id"]

SPECS: Dict[str, TableSpec] = {
    "shifts": TableSpec(
        required=KEYS + ["start", "end", "planned_seconds", "ideal_cycle_s",
                         "active_cavities", "target_good"],
        datetime_cols=["start", "end"],
        numeric_cols=["planned_seconds", "ideal_cycle_s", "active_cavities", "target_good"],
        mandatory=True,
    ),
    "states": TableSpec(
        required=KEYS + ["record_id", "start", "end", "state"],
        datetime_cols=["start", "end"],
        mandatory=True,
    ),
    "quality": TableSpec(
        required=KEYS + ["scope", "produced", "rejected"],
        numeric_cols=["produced", "rejected"],
    ),
    "messages": TableSpec(
        required=KEYS + ["record_id", "time", "message"],
        datetime_cols=["time"],
    ),
    "notes": TableSpec(
        required=KEYS + ["record_id", "start", "end", "comment"],
        datetime_cols=["start", "end"],
    ),
    "cycles": TableSpec(
        required=KEYS + ["cycle_no", "end", "duration_s", "produced"],
        datetime_cols=["end"],
        numeric_cols=["cycle_no", "duration_s", "produced"],
    ),
    "planned_breaks": TableSpec(
        required=KEYS + ["start", "end"],
        datetime_cols=["start", "end"],
    ),
}

KNOWN_STATES = {"RUN", "STOP", "BREAK", "NO_SIGNAL"}


@dataclass
class ShiftData:
    """Все таблицы одной папки с данными + предупреждения загрузки."""
    source: Path
    tables: Dict[str, pd.DataFrame]
    warnings: List[str] = field(default_factory=list)

    def __getitem__(self, name: str) -> pd.DataFrame:
        return self.tables[name]

    def for_shift(self, name: str, machine_id: str, shift_id: str) -> pd.DataFrame:
        df = self.tables[name]
        if df.empty:
            return df
        mask = (df["machine_id"] == machine_id) & (df["shift_id"] == shift_id)
        return df.loc[mask].copy()

    def shifts_list(self) -> pd.DataFrame:
        return self.tables["shifts"][["machine_id", "shift_id", "product", "start"]
                                     if "product" in self.tables["shifts"].columns
                                     else ["machine_id", "shift_id", "start"]]


_TZ_TAIL = r"\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?\s*(?:Z|[+-]\d{2}(?::?\d{2})?)$"


def _read_csv_any(path: Path) -> pd.DataFrame:
    """Читает CSV: кодировка UTF-8 (с BOM или без) или Windows-1251, разделитель запятая, точка с запятой или табуляция.

    Русский Excel сохраняет CSV с «;» и в Windows-1251, поэтому оба варианта допустимы."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")
    head = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
    sep = max([",", ";", "\t"], key=head.count)
    return pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)


def _parse_time(values: pd.Series) -> pd.Series:
    """Время в UTC. Принимает ISO со смещением (основной формат), без смещения (считается местным, +05:00)
    и формат дд.мм.гггг чч:мм:сс (день идёт первым)."""
    s = values.astype(str).str.strip()
    dayfirst = bool(len(s) and s.str.match(r"^\d{1,2}\.\d{1,2}\.\d{4}").mean() > 0.5)
    has_tz = s.str.contains(_TZ_TAIL, regex=True)
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns, UTC]")
    if has_tz.any():
        out.loc[has_tz] = pd.to_datetime(s[has_tz], utc=True, errors="coerce", format="mixed", dayfirst=dayfirst)
    if (~has_tz).any():
        naive = pd.to_datetime(s[~has_tz], errors="coerce", format="mixed", dayfirst=dayfirst)
        out.loc[~has_tz] = naive.dt.tz_localize(LOCAL_TZ, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    return out


def _empty(spec: TableSpec) -> pd.DataFrame:
    return pd.DataFrame(columns=spec.required)


def _read_table(path: Path, name: str, spec: TableSpec, warnings: List[str]) -> pd.DataFrame:
    """Читает один CSV. Для обязательных таблиц падает с DataLoadError,
    для необязательных — добавляет предупреждение и возвращает пустую таблицу."""

    def fail(msg: str) -> pd.DataFrame:
        if spec.mandatory:
            raise DataLoadError(msg)
        warnings.append(msg + " Эта часть анализа будет недоступна.")
        return _empty(spec)

    if not path.exists():
        return fail(f"Не найден файл {path.name}.")

    try:
        df = _read_csv_any(path)
    except pd.errors.EmptyDataError:
        return fail(f"Файл {path.name} пустой.")
    except UnicodeDecodeError:
        return fail(f"Не удалось прочитать {path.name}: неизвестная кодировка (нужна UTF-8 или Windows-1251).")
    except Exception as exc:  # noqa: BLE001
        return fail(f"Не удалось прочитать {path.name}: {exc}.")

    df.columns = [c.strip().lstrip("﻿") for c in df.columns]
    missing = [c for c in spec.required if c not in df.columns]
    if missing:
        return fail(f"В файле {path.name} нет колонок: {', '.join(missing)}.")

    df = df[spec.required + [c for c in df.columns if c not in spec.required]].copy()
    for col in ("machine_id", "shift_id"):
        df[col] = df[col].str.strip()

    # --- повторы: одинаковые строки, а для смен ещё и одинаковая пара (станок, смена) ---
    before = len(df)
    df = df.drop_duplicates()
    if name == "shifts":
        df = df.drop_duplicates(subset=KEYS, keep="first")
    if len(df) < before:
        warnings.append(f"{path.name}: {before - len(df)} повторяющихся строк пропущено.")

    # --- время ---
    for col in spec.datetime_cols:
        parsed = _parse_time(df[col])
        bad = int(parsed.isna().sum())
        if bad:
            warnings.append(f"{path.name}: {bad} строк с нечитаемым временем в «{col}» пропущено.")
        df[col] = parsed.dt.tz_convert(LOCAL_TZ)
    if spec.datetime_cols:
        df = df.dropna(subset=spec.datetime_cols)

    # --- числа ---
    for col in spec.numeric_cols:
        parsed = pd.to_numeric(df[col], errors="coerce")
        bad = int(parsed.isna().sum())
        if bad:
            if spec.mandatory:
                raise DataLoadError(f"В файле {path.name} колонка «{col}» содержит нечисловые значения ({bad} шт.).")
            warnings.append(f"{path.name}: {bad} строк с нечисловым «{col}» пропущено.")
        df[col] = parsed
    if spec.numeric_cols and not spec.mandatory:
        df = df.dropna(subset=spec.numeric_cols)

    if df.empty and spec.mandatory:
        raise DataLoadError(f"Файл {path.name} не содержит строк с данными.")
    return df.reset_index(drop=True)


def load_data(folder: str | Path) -> ShiftData:
    """Загружает все CSV из папки. Бросает DataLoadError, если нет критичных файлов."""
    folder = Path(folder)
    if not folder.is_dir():
        raise DataLoadError(f"Папка с данными не найдена: {folder}")

    warnings: List[str] = []
    tables: Dict[str, pd.DataFrame] = {}
    for name, spec in SPECS.items():
        tables[name] = _read_table(folder / f"{name}.csv", name, spec, warnings)

    states = tables["states"]
    states["state"] = states["state"].str.strip().str.upper()
    unknown = sorted(set(states["state"]) - KNOWN_STATES)
    if unknown:
        warnings.append(f"В states.csv встречены неизвестные состояния: {', '.join(unknown)} — они не учитываются.")

    bad_iv = int((states["end"] <= states["start"]).sum())
    if bad_iv:
        warnings.append(f"В states.csv {bad_iv} интервалов с концом не позже начала — пропущены.")
        tables["states"] = states[states["end"] > states["start"]].reset_index(drop=True)

    for w in warnings:
        log.warning(w)
    return ShiftData(source=folder, tables=tables, warnings=warnings)


def discover_datasets(root: str | Path) -> Dict[str, Path]:
    """Ищет внутри root папки, где лежит shifts.csv (для выбора набора данных в UI)."""
    root = Path(root)
    found: Dict[str, Path] = {}
    if not root.is_dir():
        return found
    for shifts_file in sorted(root.rglob("shifts.csv")):
        folder = shifts_file.parent
        found[str(folder.relative_to(root)).replace("\\", "/") or "."] = folder
    return found


def get_shift_row(data: ShiftData, machine_id: str, shift_id: str) -> Optional[pd.Series]:
    rows = data.for_shift("shifts", machine_id, shift_id)
    return None if rows.empty else rows.iloc[0]
