import io
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    import importlib
    import auth
    import schedule
    importlib.reload(auth)
    importlib.reload(schedule)
    auth.init_db()
    schedule.init_schedule()
    return auth, schedule


def test_phone(env):
    auth, _ = env
    assert auth.validate_phone("+7 (701) 123-45-67") == "+7 (701) 123-45-67"
    assert auth.validate_phone("") == ""
    with pytest.raises(auth.AuthError):
        auth.validate_phone("abc")
    with pytest.raises(auth.AuthError):
        auth.validate_phone("123")


def test_profile_and_password(env):
    auth, _ = env
    auth.update_profile("operator", phone="+7 701 000 00 00")
    p = auth.get_profile("operator")
    assert p["phone"] == "+7 701 000 00 00"
    with pytest.raises(auth.AuthError):
        auth.change_password("operator", "wrong", "newpass1", "newpass1")
    with pytest.raises(auth.AuthError):
        auth.change_password("operator", "operator123", "newpass1", "other")
    auth.change_password("operator", "operator123", "newpass1", "newpass1")
    assert auth.authenticate("operator", "newpass1")


def test_avatar(env):
    auth, _ = env
    PIL = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    PIL.new("RGB", (400, 200), (200, 30, 30)).save(buf, "PNG")
    auth.update_profile("operator", avatar=buf.getvalue())
    av = auth.get_profile("operator")["avatar"]
    assert av and PIL.open(io.BytesIO(av)).size == (256, 256)
    with pytest.raises(auth.AuthError):
        auth.process_avatar(b"not an image")
    auth.update_profile("operator", clear_avatar=True)
    assert auth.get_profile("operator")["avatar"] is None


def test_assign_unassign(env):
    auth, sch = env
    day = date.today() + timedelta(days=200)
    admin = {"username": "admin", "full_name": "A", "role": "admin"}
    n = sch.assign(["operator", "master"], day, day + timedelta(days=2), 2, "TPA-02", by=admin)
    assert n == 6
    sch.assign(["operator"], day, day, 3, "TPA-01", by=admin)          # заменяет, а не дублирует
    df = sch.list_assignments(day, day, "operator")
    assert len(df) == 1 and int(df.iloc[0]["shift_no"]) == 3
    assert sch.next_shift("operator", day)["machine_id"] == "TPA-01"
    assert sch.unassign("operator", day, day + timedelta(days=2), by=admin) == 3
    with pytest.raises(sch.ScheduleError):
        sch.assign([], day, day, 1, "TPA-01")
    with pytest.raises(sch.ScheduleError):
        sch.assign(["operator"], day, day - timedelta(days=1), 1, "TPA-01")
    assert len(auth.list_audit(actions=["shift_assigned", "shift_unassigned"])) >= 3


def test_views_and_perms(env):
    auth, sch = env
    today = date.today()
    users = auth.list_users()
    grid = sch.week_grid(sch.week_start(today), users)
    assert len(grid) == len(users) and grid.shape[1] == 8
    assert sch.coverage(sch.week_start(today)).shape == (3, 8)
    html = sch.month_calendar_html("operator", today.year, today.month, today)
    assert "cal-today" in html
    assert auth.can({"role": "manager"}, "manage_schedule") and not auth.can({"role": "operator"}, "manage_schedule")
    assert auth.user_activity("operator")["total"] == 0
