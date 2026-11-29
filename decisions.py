"""Решения мастера: сохранение выбора и пересчёт минут по причинам.

Выбор хранится в таблице decisions базы данных (общая база app_data/app.db) и переживает перезапуск.
Запись: набор данных, станок, смена, остановка → категория, категория ИИ, статус (confirmed / corrected),
уточнение, автор (логин, ФИО, роль) и время. Старые файлы decisions/*.json переносятся в базу автоматически.
Суммарный простой от выбора мастера не меняется — меняется только распределение по причинам.
"""
from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

from ai_reasoning import AIResult, effective_category
from config import CATEGORIES_WITH_CLARIFY, CAT_CLARIFY, CAT_OTHER, DECISIONS_DIR, LOCAL_TZ

STATUS_CONFIRMED = "confirmed"   # мастер согласился с ИИ
STATUS_CORRECTED = "corrected"   # мастер выбрал другую причину


def _conn():
    import auth
    from store import init_store
    init_store()
    return auth._conn()


def migrate_json(folder: Optional[Path] = None) -> int:
    """Переносит старые файлы decisions/*.json (хранились до перехода на базу) в таблицу decisions.
    Перенесённый файл получает суффикс .imported, повторно не читается."""
    folder = Path(folder or DECISIONS_DIR)
    if not folder.is_dir():
        return 0
    n = 0
    with closing(_conn()) as c:
        for p in sorted(folder.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                machine, _, shift = p.stem.partition("_")
                for stop_id, e in (data if isinstance(data, dict) else {}).items():
                    c.execute("INSERT OR IGNORE INTO decisions(dataset_id,machine_id,shift_id,stop_id,category,ai_category,"
                              "status,detail,by_user,by_name,by_role,ts) VALUES('',?,?,?,?,?,?,?,?,?,?,?)",
                              (machine, shift, stop_id, e.get("category", ""), e.get("ai_category", ""),
                               e.get("status", ""), e.get("detail", ""), e.get("by", ""), e.get("by_name", ""),
                               e.get("by_role", ""), e.get("ts", "")))
                    n += 1
                c.commit()
                os.replace(p, p.with_suffix(".json.imported"))
            except (json.JSONDecodeError, OSError):
                continue                      # повреждённый файл не должен ронять приложение
    return n


def load_decisions(machine_id: str, shift_id: str, dataset: str = "") -> Dict[str, dict]:
    """Решения по смене: {stop_id: запись}. Записи старого формата (без набора данных) тоже видны."""
    with closing(_conn()) as c:
        rows = c.execute("SELECT * FROM decisions WHERE machine_id=? AND shift_id=? AND dataset_id IN ('', ?) "
                         "ORDER BY (dataset_id=''), ts", (machine_id, shift_id, dataset)).fetchall()
    out: Dict[str, dict] = {}
    for r in rows:                                   # записи набора идут позже и перекрывают старые
        out[r["stop_id"]] = {"category": r["category"], "ai_category": r["ai_category"], "status": r["status"],
                             "detail": r["detail"] or "", "by": r["by_user"], "by_name": r["by_name"],
                             "by_role": r["by_role"], "ts": r["ts"]}
    return out


def save_decision(machine_id: str, shift_id: str, stop_id: str, category: str,
                  ai_category: str, user: Optional[dict] = None, detail: str = "", dataset: str = "") -> dict:
    """Сохраняет причину остановки в базе (транзакция: запись целиком или никак).

    user   — кто вносит запись (username, full_name, role): хранится вместе с причиной;
    detail — конкретная причина текстом; для категории «иное» обязательна.
    """
    if category not in CATEGORIES_WITH_CLARIFY or category == CAT_CLARIFY:
        raise ValueError(f"Недопустимая категория: {category!r}")
    detail = (detail or "").strip()
    if category == CAT_OTHER and len(detail) < 3:
        raise ValueError("Для причины «иное» укажите, что именно произошло.")
    u = user or {}
    entry = {
        "category": category, "ai_category": ai_category,
        "status": STATUS_CONFIRMED if category == ai_category else STATUS_CORRECTED,
        "detail": detail[:300],
        "by": u.get("username", ""), "by_name": u.get("full_name", ""), "by_role": u.get("role", ""),
        "ts": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
    }
    with closing(_conn()) as c:
        c.execute("INSERT OR REPLACE INTO decisions(dataset_id,machine_id,shift_id,stop_id,category,ai_category,status,"
                  "detail,by_user,by_name,by_role,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (dataset, machine_id, shift_id, stop_id, category, ai_category, entry["status"], entry["detail"],
                   entry["by"], entry["by_name"], entry["by_role"], entry["ts"]))
        c.commit()
    return entry


def reset_decisions(machine_id: str, shift_id: str, dataset: str = "") -> None:
    """Сбрасывает выбор мастера по смене (для повторной демонстрации)."""
    with closing(_conn()) as c:
        c.execute("DELETE FROM decisions WHERE machine_id=? AND shift_id=? AND dataset_id IN ('', ?)",
                  (machine_id, shift_id, dataset))
        c.commit()


def resolve_categories(stops: pd.DataFrame, ai: Dict[str, AIResult],
                       decisions: Dict[str, dict]) -> pd.DataFrame:
    """Добавляет к остановкам итоговую категорию и статус.

    status: 'confirmed' / 'corrected' — причину внёс сотрудник (автор и уточнение в колонках by_name, detail); 'ai' — предварительно по ИИ;
            'clarify' — нужен выбор мастера; 'no_signal' — данных нет.
    """
    out = stops.copy()
    cats, statuses, details, authors, stamps = [], [], [], [], []
    for _, s in out.iterrows():
        sid = s["stop_id"]
        d = decisions.get(sid) if s["kind"] != "NO_SIGNAL" else None
        has_d = bool(d) and d.get("category") in CATEGORIES_WITH_CLARIFY
        details.append(d.get("detail", "") if has_d else "")
        authors.append((d.get("by_name") or d.get("by") or "") if has_d else "")
        stamps.append(d.get("ts", "") if has_d else "")
        if s["kind"] == "NO_SIGNAL":
            cats.append("нет связи"); statuses.append("no_signal"); continue
        if has_d:
            cats.append(d["category"]); statuses.append(d.get("status", STATUS_CORRECTED))
            continue
        res = ai.get(sid)
        if res is None:
            cats.append(CAT_CLARIFY); statuses.append("clarify")
        else:
            eff = effective_category(res)
            cats.append(eff); statuses.append("clarify" if eff == CAT_CLARIFY else "ai")
    out["category"], out["status"] = cats, statuses
    out["detail"], out["by_name"], out["decided_ts"] = details, authors, stamps
    return out


def minutes_by_reason(resolved: pd.DataFrame) -> pd.DataFrame:
    """Минуты простоя по причинам (только STOP). Сумма всегда равна минутам STOP."""
    stops = resolved[resolved["kind"] == "STOP"]
    order = CATEGORIES_WITH_CLARIFY
    grouped = stops.groupby("category")["minutes"].sum().reindex(order, fill_value=0.0)
    return grouped.rename_axis("category").reset_index(name="minutes")
