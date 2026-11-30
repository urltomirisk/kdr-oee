"""Роли, регистрация, журнал правок и запись причины с автором."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth  # noqa: E402
import decisions  # noqa: E402
from config import CAT_OTHER  # noqa: E402


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    auth.init_db()
    return tmp_path


def test_demo_accounts_login(db):
    for username, _, role, password, _ in auth.DEMO_USERS:
        u = auth.authenticate(username, password)
        assert u and u["role"] == role
    assert auth.authenticate("master", "wrong") is None
    assert auth.authenticate("nobody", "x") is None


def test_register_gives_operator_and_validates(db):
    u = auth.create_user("petrov", "Петров Пётр", "secret1", password2="secret1")
    assert u["role"] == "operator"
    with pytest.raises(auth.AuthError):
        auth.create_user("petrov", "Петров Пётр", "secret1")           # занято
    with pytest.raises(auth.AuthError):
        auth.create_user("x", "Имя Фамилия", "secret1")                # короткий логин
    with pytest.raises(auth.AuthError):
        auth.create_user("okname", "Имя Фамилия", "123")               # короткий пароль
    with pytest.raises(auth.AuthError):
        auth.create_user("okname", "Имя Фамилия", "secret1", password2="other")


def test_permissions(db):
    op, ms = auth.authenticate("operator", "operator123"), auth.authenticate("master", "master123")
    mg, ad = auth.authenticate("manager", "manager123"), auth.authenticate("admin", "admin123")
    assert auth.can(op, "edit_reason") and not auth.can(op, "bulk_accept") and not auth.can(op, "view_report")
    assert auth.can(ms, "bulk_accept") and auth.can(ms, "view_audit")
    assert auth.can(mg, "view_report") and not auth.can(mg, "edit_reason")
    assert auth.can(ad, "manage_users") and not auth.can(ms, "manage_users")


def test_role_change_and_password_reset(db):
    auth.set_role("operator", "master")
    assert auth.authenticate("operator", "operator123")["role"] == "master"
    auth.reset_password("operator", "newpass1")
    assert auth.authenticate("operator", "operator123") is None
    assert auth.authenticate("operator", "newpass1")


def test_decision_stores_author_and_requires_detail(tmp_path):
    user = {"username": "master", "full_name": "Иванов Александр", "role": "master"}
    with pytest.raises(ValueError):
        decisions.save_decision("TPA-01", "S01", "S01-D0", CAT_OTHER, "иное", user=user)
    e = decisions.save_decision("TPA-01", "S01", "S01-D0", CAT_OTHER, "иное", user=user,
                                detail="отключили электричество")
    assert e["by"] == "master" and e["by_name"] == "Иванов Александр" and e["detail"].startswith("отключили")
    e2 = decisions.save_decision("TPA-01", "S01", "S01-D1", "поломка", "поломка", user=user)
    assert e2["status"] == "confirmed" and e2["detail"] == ""


def test_audit_log_and_export(db):
    user = auth.authenticate("master", "master123")
    auth.log_action(user, "reason_saved", "S01", "S01-D0", {"old": "ИИ: поломка", "new": "иное", "detail": "нет света"})
    auth.log_action(user, "login")
    df = auth.list_audit("S01")
    assert len(df) == 1 and df.iloc[0]["Кто"] == "Иванов Александр" and "нет света" in df.iloc[0]["Подробности"]
    assert len(auth.list_audit()) == 2


def test_demo_mode_switch_and_users_per_role(monkeypatch):
    monkeypatch.delenv("KDR_DEMO_MODE", raising=False)
    assert auth.demo_mode() is True                    # по умолчанию включён
    monkeypatch.setenv("KDR_DEMO_MODE", "0")
    assert auth.demo_mode() is False
    monkeypatch.setenv("KDR_DEMO_MODE", "1")
    auth.init_db()
    for role in auth.ROLES:
        u = auth.demo_user(role)
        assert u["role"] == role and u["username"]
    assert auth.can(auth.demo_user("admin"), "manage_users") and not auth.can(auth.demo_user("master"), "manage_users")
    with pytest.raises(auth.AuthError):
        auth.demo_user("hacker")
