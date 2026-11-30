"""Пользователи, роли, права и журнал правок (SQLite, без внешних сервисов).

Роли:
    operator — оператор ТПА: смотрит смену, записывает причину остановки;
    master   — мастер смены: всё то же + подтверждает причины пачкой, отчёты, журнал, загрузка данных;
    manager  — руководитель: отчёты и журнал правок, только просмотр;
    admin    — администратор: пользователи и роли, просмотр всего.

Каждая запись причины хранит, кто и когда её внёс; все действия попадают в журнал правок.
Пароли хранятся только в виде PBKDF2-хеша с солью.
Самостоятельная регистрация создаёт учётную запись с минимальной ролью «оператор»;
роль повышает только администратор.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from config import BASE_DIR, LOCAL_TZ

ROLES = {"operator": "Оператор", "master": "Мастер смены", "manager": "Руководитель", "admin": "Администратор"}
ROLE_ORDER = ["operator", "master", "manager", "admin"]

PERMS: Dict[str, set] = {
    "edit_reason": {"operator", "master"},          # вносить и подтверждать причины остановок
    "bulk_accept": {"master"},                      # принять все предложения ИИ одной кнопкой
    "view_report": {"master", "manager", "admin"},
    "view_calc": {"master", "manager", "admin"},
    "view_audit": {"master", "manager", "admin"},
    "manage_users": {"admin"},
    "upload_data": {"master", "manager", "admin"},   # загружать историю станков (CSV)
    "manage_machines": {"manager", "admin"},         # цена изделия и режим работы каждого станка
    "delete_dataset": {"admin"},
    "manage_schedule": {"manager", "admin"},        # ставить работников на смены
    "ai_mode": {"master", "admin"},
    "reset_demo": {"master", "admin"},
}

PBKDF2_ROUNDS = 200_000
USERNAME_RE = re.compile(r"^[a-z0-9_.\-]{3,32}$")

# Демонстрационные учётные записи (в пилоте удаляются или получают новые пароли).
DEMO_USERS = [
    ("admin", "Администратор системы", "admin", "admin123", "Администратор"),
    ("master", "Иванов Александр", "master", "master123", "Мастер смены"),
    ("operator", "Петров Сергей", "operator", "operator123", "Оператор ТПА"),
    ("manager", "Ахметова Айгерим", "manager", "manager123", "Начальник производства"),
]

ACTION_TITLES = {
    "login": "Вход в систему", "logout": "Выход", "register": "Регистрация",
    "reason_saved": "Записал причину остановки", "reason_changed": "Изменил причину остановки",
    "bulk_accept": "Принял предложения ИИ", "reset_reasons": "Сбросил причины смены",
    "user_created": "Создал пользователя", "role_changed": "Изменил роль", "password_reset": "Сменил пароль",
    "profile_updated": "Обновил профиль", "password_changed": "Сменил свой пароль",
    "shift_assigned": "Назначил на смену", "shift_unassigned": "Снял со смены",
    "data_uploaded": "Загрузил данные",
    "data_purged": "Автоочистка старых данных", "dataset_deleted": "Удалил набор данных", "machine_saved": "Изменил настройки станка",
}


class AuthError(Exception):
    """Ошибка входа/регистрации; текст безопасно показывать пользователю."""


def db_path() -> Path:
    return Path(os.getenv("KDR_DB_PATH") or (BASE_DIR / "app_data" / "app.db"))


def _conn() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS).hex()


def now_iso() -> str:
    return datetime.now(LOCAL_TZ).isoformat(timespec="seconds")


def init_db() -> None:
    """Создаёт таблицы и демонстрационные учётные записи (только если пользователей ещё нет)."""
    with closing(_conn()) as c:
        c.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                username TEXT PRIMARY KEY, full_name TEXT NOT NULL, position TEXT DEFAULT '',
                role TEXT NOT NULL, salt TEXT NOT NULL, pw_hash TEXT NOT NULL, created TEXT NOT NULL,
                phone TEXT DEFAULT '', avatar BLOB);
            CREATE TABLE IF NOT EXISTS audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, username TEXT, full_name TEXT, role TEXT,
                action TEXT NOT NULL, shift_id TEXT DEFAULT '', stop_id TEXT DEFAULT '', details TEXT DEFAULT '{}');
        """)
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}      # миграция старой базы
        if "phone" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN phone TEXT DEFAULT ''")
        if "avatar" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN avatar BLOB")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            for username, full_name, role, password, position in DEMO_USERS:
                if username == "admin" and os.getenv("KDR_ADMIN_PASSWORD"):
                    password = os.environ["KDR_ADMIN_PASSWORD"]    # на сервере пароль админа не «admin123»
                salt = secrets.token_bytes(16)
                c.execute("INSERT INTO users(username,full_name,position,role,salt,pw_hash,created) VALUES(?,?,?,?,?,?,?)",
                          (username, full_name, position, role, salt.hex(), _hash(password, salt), now_iso()))
        c.commit()


def _public(row: sqlite3.Row) -> dict:
    return {"username": row["username"], "full_name": row["full_name"], "role": row["role"],
            "position": row["position"] or ROLES.get(row["role"], ""), "phone": row["phone"] or ""}


def validate_new_user(username: str, full_name: str, password: str, password2: Optional[str] = None) -> str:
    username = (username or "").strip().lower()
    if not full_name or len(full_name.strip()) < 3:
        raise AuthError("Укажите фамилию и имя.")
    if not USERNAME_RE.match(username):
        raise AuthError("Логин: 3–32 символа, латинские буквы, цифры, точка, дефис или подчёркивание.")
    if len(password or "") < 6:
        raise AuthError("Пароль должен быть не короче 6 символов.")
    if password2 is not None and password != password2:
        raise AuthError("Пароли не совпадают.")
    return username


def create_user(username: str, full_name: str, password: str, role: str = "operator",
                position: str = "", password2: Optional[str] = None) -> dict:
    username = validate_new_user(username, full_name, password, password2)
    if role not in ROLES:
        raise AuthError("Неизвестная роль.")
    salt = secrets.token_bytes(16)
    with closing(_conn()) as c:
        try:
            c.execute("INSERT INTO users(username,full_name,position,role,salt,pw_hash,created) VALUES(?,?,?,?,?,?,?)",
                      (username, full_name.strip(), position.strip() or ROLES[role], role,
                       salt.hex(), _hash(password, salt), now_iso()))
            c.commit()
        except sqlite3.IntegrityError:
            raise AuthError("Такой логин уже занят.") from None
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return _public(row)


def authenticate(username: str, password: str) -> Optional[dict]:
    """Возвращает данные пользователя или None. Время проверки не зависит от того, есть ли логин."""
    username = (username or "").strip().lower()
    with closing(_conn()) as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    salt = bytes.fromhex(row["salt"]) if row else b"\0" * 16
    calc = _hash(password or "", salt)
    if row and hmac.compare_digest(calc, row["pw_hash"]):
        return _public(row)
    return None


def demo_mode() -> bool:
    """Демо-режим: вход без пароля и переключатель ролей (для жюри и показа). По умолчанию включён.
    Для пилота задайте KDR_DEMO_MODE=0: тогда нужен вход по логину и паролю."""
    return os.getenv("KDR_DEMO_MODE", "1").strip().lower() not in ("0", "false", "no", "нет")


def demo_user(role: str) -> dict:
    """Пользователь для демо-режима: демонстрационная учётная запись нужной роли (без проверки пароля)."""
    for username, full_name, r, _pw, position in DEMO_USERS:
        if r == role:
            with closing(_conn()) as c:
                row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if row:
                return _public(row)
            return {"username": username, "full_name": full_name, "role": r, "position": position, "phone": ""}
    raise AuthError("Неизвестная роль.")


def list_users() -> List[dict]:
    with closing(_conn()) as c:
        rows = c.execute("SELECT * FROM users ORDER BY created, username").fetchall()
    return [{**_public(r), "created": r["created"]} for r in rows]


def set_role(username: str, role: str) -> None:
    if role not in ROLES:
        raise AuthError("Неизвестная роль.")
    with closing(_conn()) as c:
        c.execute("UPDATE users SET role=?, position=CASE WHEN position IN (?,?,?,?) THEN ? ELSE position END "
                  "WHERE username=?", (role, *ROLES.values(), ROLES[role], username))
        c.commit()


def reset_password(username: str, new_password: str) -> None:
    if len(new_password or "") < 6:
        raise AuthError("Пароль должен быть не короче 6 символов.")
    salt = secrets.token_bytes(16)
    with closing(_conn()) as c:
        c.execute("UPDATE users SET salt=?, pw_hash=? WHERE username=?",
                  (salt.hex(), _hash(new_password, salt), username))
        c.commit()


# ------------------------------------------------------------------ права
def can(user: Optional[dict], perm: str) -> bool:
    return bool(user) and user.get("role") in PERMS.get(perm, set())


def role_title(user: dict) -> str:
    return ROLES.get(user.get("role", ""), "")


def short_name(full_name: str) -> str:
    """«Иванов Александр» → «Иванов А.»"""
    parts = (full_name or "").split()
    return f"{parts[0]} {parts[1][0]}." if len(parts) >= 2 else (parts[0] if parts else "")


# ------------------------------------------------------------------ журнал правок
def log_action(user: Optional[dict], action: str, shift_id: str = "", stop_id: str = "",
               details: Optional[dict] = None) -> None:
    u = user or {}
    with closing(_conn()) as c:
        c.execute("INSERT INTO audit(ts,username,full_name,role,action,shift_id,stop_id,details) VALUES(?,?,?,?,?,?,?,?)",
                  (now_iso(), u.get("username", ""), u.get("full_name", ""), u.get("role", ""), action,
                   shift_id, stop_id, json.dumps(details or {}, ensure_ascii=False)))
        c.commit()


def _details_text(raw: str) -> str:
    try:
        d = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw
    parts = []
    if d.get("old") or d.get("new"):
        parts.append(f"{d.get('old') or '—'} → {d.get('new') or '—'}")
    if d.get("detail"):
        parts.append(f"уточнение: {d['detail']}")
    if d.get("info"):
        parts.append(str(d["info"]))
    for k, label in (("count", "остановок"), ("target", "пользователь"), ("role", "роль")):
        if d.get(k) not in (None, ""):
            parts.append(f"{label}: {d[k]}")
    return "; ".join(parts)


def list_audit(shift_id: Optional[str] = None, limit: int = 500, username: Optional[str] = None,
               actions: Optional[List[str]] = None) -> pd.DataFrame:
    where, args = [], []
    if shift_id:
        where.append("shift_id=?")
        args.append(shift_id)
    if username:
        where.append("username=?")
        args.append(username)
    if actions:
        where.append("action IN (%s)" % ",".join("?" * len(actions)))
        args.extend(actions)
    q = "SELECT * FROM audit" + (" WHERE " + " AND ".join(where) if where else "")
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with closing(_conn()) as c:
        rows = c.execute(q, args).fetchall()
    return pd.DataFrame({
        "Время": [r["ts"].replace("T", " ")[:19] for r in rows],
        "Кто": [r["full_name"] or r["username"] for r in rows],
        "Роль": [ROLES.get(r["role"], r["role"]) for r in rows],
        "Действие": [ACTION_TITLES.get(r["action"], r["action"]) for r in rows],
        "Смена": [r["shift_id"] for r in rows],
        "Остановка": [r["stop_id"] for r in rows],
        "Подробности": [_details_text(r["details"]) for r in rows],
    })


# ------------------------------------------------------------------ профиль
PHONE_RE = re.compile(r"^\+?[0-9\s\-()]{7,24}$")
REASON_ACTIONS = ["reason_saved", "reason_changed", "bulk_accept"]


def validate_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if not phone:
        return ""
    if not PHONE_RE.match(phone) or sum(ch.isdigit() for ch in phone) < 7:
        raise AuthError("Телефон: только цифры, пробелы, скобки, дефис и «+», не меньше 7 цифр.")
    return phone


def process_avatar(raw: bytes) -> bytes:
    """Приводит фото к квадрату 256×256 (JPEG). Ограничение исходного файла — 3 МБ."""
    if not raw:
        raise AuthError("Файл пустой.")
    if len(raw) > 3_000_000:
        raise AuthError("Файл больше 3 МБ. Выберите фото поменьше.")
    try:
        import io
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
        img = ImageOps.fit(img, (256, 256))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        return buf.getvalue()
    except Exception:  # noqa: BLE001 — любой битый файл
        raise AuthError("Не удалось прочитать картинку. Загрузите JPG или PNG.") from None


def get_profile(username: str) -> Optional[dict]:
    with closing(_conn()) as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        return None
    return {**_public(row), "avatar": row["avatar"], "created": row["created"]}


def update_profile(username: str, phone: Optional[str] = None, avatar: Optional[bytes] = None,
                   clear_avatar: bool = False) -> None:
    sets, args = [], []
    if phone is not None:
        sets.append("phone=?")
        args.append(validate_phone(phone))
    if avatar:
        sets.append("avatar=?")
        args.append(process_avatar(avatar))
    elif clear_avatar:
        sets.append("avatar=NULL")
    if not sets:
        return
    with closing(_conn()) as c:
        c.execute(f"UPDATE users SET {', '.join(sets)} WHERE username=?", (*args, username))
        c.commit()


def change_password(username: str, old: str, new: str, new2: str) -> None:
    if not authenticate(username, old):
        raise AuthError("Текущий пароль указан неверно.")
    if new != new2:
        raise AuthError("Новые пароли не совпадают.")
    reset_password(username, new)


def user_activity(username: str) -> dict:
    """Сколько причин остановок записал сотрудник: всего и за последние 7 дней."""
    df_all = list_audit(username=username, actions=REASON_ACTIONS, limit=5000)
    week_ago = datetime.now(LOCAL_TZ).timestamp() - 7 * 86400
    week = 0
    for t in df_all["Время"] if len(df_all) else []:
        try:
            if datetime.fromisoformat(t).replace(tzinfo=LOCAL_TZ).timestamp() >= week_ago:
                week += 1
        except ValueError:
            pass
    return {"total": len(df_all), "week": week, "recent": df_all.head(30)}
