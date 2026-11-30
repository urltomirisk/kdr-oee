"""Дымовой тест интерфейса: приложение запускается без ошибок и сохраняет выбор мастера.
Пропускается, если streamlit/plotly не установлены."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
pytest.importorskip("plotly")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


MASTER = {"username": "master", "full_name": "Иванов Александр", "role": "master", "position": "Мастер смены"}


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    import streamlit as st
    import store
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "app.db"))
    # у каждого теста своя база: сбрасываем кэши Streamlit и список уже созданных баз (иначе таблиц в новой базе нет)
    st.cache_resource.clear()
    st.cache_data.clear()
    store._INITED.clear()


def _run(user=MASTER):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
    if user:
        at.session_state["user"] = user
    return at.run()


def test_login_screen_without_user(monkeypatch):
    monkeypatch.setenv("KDR_DEMO_MODE", "0")          # режим пилота: нужен вход по паролю
    at = _run(user=None)
    assert not at.exception, [e.value for e in at.exception]
    assert any(b.label == "Войти" for b in at.get("form_submit_button")) or at.text_input


def test_app_starts_and_shows_76_percent(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    at = _run()
    assert not at.exception, [e.value for e in at.exception]
    # показатели выводятся карточками (html в markdown); неразрывные пробелы приводим к обычным
    values = [m.value.replace("\xa0", " ").replace("\u202f", " ") for m in at.markdown]
    assert any("76,0 %" in v for v in values), "OEE 76,0 % не найден на экране"
    assert any("1 368" in v for v in values), "принято годных 1 368 не найдено на экране"


def test_accept_ai_suggestions_saves_decisions(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    at = _run()
    btn = [b for b in at.button if "Принять все" in b.label]
    assert btn, "кнопка подтверждения не найдена"
    btn[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    import decisions
    dec = decisions.load_decisions("TPA-01", "S01", "basic")        # причины лежат в базе данных
    assert dec and all(d["by"] == "master" for d in dec.values())
    assert any(d["category"] == "поломка" for d in dec.values())


def test_data_and_forecast_tabs_render(monkeypatch):
    """Вкладки «Данные» и «Прогноз» открываются без ошибок; в прогнозе есть сводка по станкам."""
    monkeypatch.setenv("AI_MODE", "mock")
    at = _run({**MASTER, "role": "manager", "username": "manager", "full_name": "Ахметова Айгерим"})
    assert not at.exception, [e.value for e in at.exception]
    texts = " ".join(m.value for m in at.markdown)
    assert "Настройки станков" in texts and "Загрузить файлы смен" in texts


def test_live_mode_starts_and_shows_status(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    at = _run()
    start = [b for b in at.button if b.key == "live_toggle"]
    assert start, "кнопка запуска онлайн-режима не найдена"
    start[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("РАБОТАЕТ" in m.value for m in at.markdown)


def test_operator_has_no_bulk_accept_and_no_report(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    op = {"username": "operator", "full_name": "Петров Сергей", "role": "operator", "position": "Оператор"}
    at = _run(user=op)
    assert not at.exception, [e.value for e in at.exception]
    assert not [b for b in at.button if "Принять все" in b.label]
    assert [t.label for t in at.tabs] == ["Смена", "Помощник", "Онлайн", "Кабинет"]


def test_manager_is_read_only(monkeypatch):
    monkeypatch.setenv("AI_MODE", "mock")
    mg = {"username": "manager", "full_name": "Ахметова Айгерим", "role": "manager", "position": "Начальник"}
    at = _run(user=mg)
    assert not at.exception, [e.value for e in at.exception]
    assert not [b for b in at.button if b.label in ("Подтвердить причину", "Сохранить причину")]
    assert at.tabs[0].label == "Отчёт"


def test_demo_mode_opens_without_login_and_switches_roles(monkeypatch):
    monkeypatch.setenv("KDR_DEMO_MODE", "1")
    monkeypatch.setenv("AI_MODE", "mock")
    at = _run(user=None)                              # без входа: сразу приложение под ролью мастера
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["user"]["role"] == "master"
    roles = [r for r in at.radio if r.key == "demo_role"]
    assert roles, "нет переключателя ролей"
    roles[0].set_value("operator").run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["user"]["role"] == "operator"
