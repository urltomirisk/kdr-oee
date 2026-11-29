"""Хранилище в базе: импорт CSV, дозагрузка истории, настройки станков, решения мастера."""
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decisions  # noqa: E402
import store  # noqa: E402
from data_loader import DataLoadError, load_data  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    store._INITED.clear()
    store.init_store()
    return tmp_path


def test_import_basic_gives_same_data_and_76_percent(db):
    info = store.import_folder(DATA / "basic", "basic", "Базовый")
    assert info["shifts_total"] == 1 and info["machines"] == ["TPA-01"]
    from_db = store.load_dataset("basic")
    from_csv = load_data(DATA / "basic")
    for name in from_csv.tables:
        a, b = from_csv.tables[name].reset_index(drop=True), from_db.tables[name].reset_index(drop=True)
        assert list(a.columns) == list(b.columns), name
        assert len(a) == len(b), name
    assert compute_shift_oee(from_db, "TPA-01", "S01").oee == pytest.approx(0.76)
    assert compute_shift_oee(from_db, "TPA-01", "S01").shortfall == 132


def test_append_adds_history_and_reimport_does_not_duplicate(db):
    store.import_folder(DATA / "basic", "plant", "Завод")
    store.import_folder(DATA / "unseen", "plant", "Завод", mode="append")
    d = store.load_dataset("plant")
    n = len(d["shifts"])
    assert n == 1 + len(load_data(DATA / "unseen")["shifts"])
    store.import_folder(DATA / "unseen", "plant", "Завод", mode="append")      # повторная загрузка
    d2 = store.load_dataset("plant")
    assert len(d2["shifts"]) == n and len(d2["states"]) == len(d["states"])
    assert set(store.list_datasets()["machines"]) >= {"TPA-01, TPA-02"} or "TPA-02" in store.list_datasets().iloc[0]["machines"]
    # смена из дозагрузки считается теми же формулами
    for m, s in zip(d2["shifts"]["machine_id"], d2["shifts"]["shift_id"]):
        compute_shift_oee(d2, m, s)


def test_replace_and_delete(db):
    store.import_folder(DATA / "basic", "x", "X")
    store.import_folder(DATA / "unseen", "x", "X", mode="replace")
    assert "S01" not in set(store.load_dataset("x")["shifts"]["shift_id"])
    store.delete_dataset("x")
    with pytest.raises(DataLoadError):
        store.load_dataset("x")


def test_upload_validation_messages(db):
    with pytest.raises(DataLoadError):
        store.import_uploads({"notes.csv": b"a,b\n1,2\n"}, "u", "U")
    bad = "machine_id,shift_id\nTPA-01,S1\n".encode("utf-8")
    with pytest.raises(DataLoadError):
        store.import_uploads({"shifts.csv": bad, "states.csv": bad}, "u", "U")


def test_upload_files_roundtrip(db):
    files = {p.name: p.read_bytes() for p in (DATA / "basic").glob("*.csv")}
    info = store.import_uploads(files, "up", "Моя загрузка", by="master")
    assert info["shifts_total"] == 1
    assert store.list_datasets().set_index("id").loc["up", "title"] == "Моя загрузка"


def test_machine_settings_are_per_machine(db):
    store.import_folder(DATA / "basic", "a", "A")
    store.import_folder(DATA / "unseen", "b", "B")
    m = store.list_machines().set_index("machine_id")
    assert {"TPA-01", "TPA-02"} <= set(m.index) and m.loc["TPA-01", "is_default"]
    store.save_machine("TPA-02", 320.0, 2, 6, by="manager")
    assert store.get_machine("TPA-02")["unit_price"] == 320.0 and not store.get_machine("TPA-02")["is_default"]
    assert store.get_machine("TPA-01")["unit_price"] == store.DEFAULT_PRICE
    with pytest.raises(store.StoreError):
        store.save_machine("TPA-02", -1, 3, 7)
    with pytest.raises(store.StoreError):
        store.save_machine("TPA-02", 100, 9, 7)


def test_decisions_in_db_and_json_migration(db, tmp_path):
    decisions.save_decision("TPA-01", "S01", "S01-D0", "переналадка", "поломка", dataset="basic",
                            user={"username": "master", "full_name": "М", "role": "master"})
    assert decisions.load_decisions("TPA-01", "S01", "basic")["S01-D0"]["status"] == "corrected"
    assert decisions.load_decisions("TPA-01", "S01", "other") == {}          # другой набор — другие решения
    decisions.reset_decisions("TPA-01", "S01", "basic")
    assert decisions.load_decisions("TPA-01", "S01", "basic") == {}
    old = tmp_path / "old"
    old.mkdir()
    (old / "TPA-01_S01.json").write_text(json.dumps({"S01-D1": {"category": "поломка", "ai_category": "поломка",
                                                                 "status": "confirmed", "by": "master"}}), encoding="utf-8")
    assert decisions.migrate_json(old) == 1
    assert decisions.load_decisions("TPA-01", "S01", "basic")["S01-D1"]["category"] == "поломка"
    assert decisions.migrate_json(old) == 0                                   # повторно не переносится


def test_fleet_uses_own_price_per_machine(db):
    import fleet
    store.import_folder(DATA / "basic", "plant", "Завод")
    store.import_folder(DATA / "unseen", "plant", "Завод", mode="append")
    data = store.load_dataset("plant")
    losses = fleet.fleet_losses(data)
    assert set(losses["machine_id"]) == {"TPA-01", "TPA-02"}
    s1 = fleet.fleet_summary(losses, store.list_machines()).set_index("Станок")
    store.save_machine("TPA-02", 1000.0, 2, 5, by="manager")
    s2 = fleet.fleet_summary(losses, store.list_machines()).set_index("Станок")
    assert s2.loc["TPA-01", "Год"] == pytest.approx(s1.loc["TPA-01", "Год"])          # первый станок не затронут
    assert s2.loc["TPA-02", "Год"] != pytest.approx(s1.loc["TPA-02", "Год"])
    assert s2.loc["Всего", "Год"] == pytest.approx(s2.loc["TPA-01", "Год"] + s2.loc["TPA-02", "Год"])
    # по первой смене без остановок потери TPA-01 соответствуют ручному расчёту: 432 шт за смену при 500 тг
    only = fleet.fleet_summary(losses[losses["shift_id"] == "S01"], store.list_machines()).set_index("Станок")
    assert only.loc["TPA-01", "Потери за смену, шт"] == pytest.approx(432.0, abs=1.0)
    assert only.loc["TPA-01", "Смена"] == pytest.approx(432.0 * 500, rel=1e-3)


# ---------------------------------------------------------------- результаты расчёта и автоочистка
def _two_sets(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    store.init_store()
    store.import_folder(DATA / "basic", "basic", "Базовый", by="t", builtin=True)
    store.import_folder(DATA / "unseen", "up", "Загруженный", by="t")


def test_results_saved_once_without_duplicates(tmp_path, monkeypatch):
    _two_sets(tmp_path, monkeypatch)
    r1 = store.load_results("basic")
    assert len(r1) == 1 and round(float(r1.iloc[0]["oee"]) * 100, 6) == 76.0
    store.import_folder(DATA / "unseen", "up", "Загруженный", by="t", mode="append")     # повторная загрузка
    store.import_folder(DATA / "unseen", "up", "Загруженный", by="t", mode="append")
    up = store.load_results("up")
    assert len(up) == len(set(zip(up.machine_id, up.shift_id))) == 2        # S11 и S12, без дублей


def test_results_backfill_for_old_dataset(tmp_path, monkeypatch):
    _two_sets(tmp_path, monkeypatch)
    import auth
    from contextlib import closing
    with closing(auth._conn()) as c:
        c.execute("DELETE FROM shift_results WHERE dataset_id='basic'")
        c.commit()
    assert len(store.load_results("basic")) == 1                          # посчитано заново и сохранено
    with closing(auth._conn()) as c:
        assert c.execute("SELECT COUNT(*) FROM shift_results WHERE dataset_id='basic'").fetchone()[0] == 1


def test_purge_removes_only_old_uploaded_data(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from config import LOCAL_TZ
    _two_sets(tmp_path, monkeypatch)
    soon = datetime(2026, 11, 29, tzinfo=LOCAL_TZ)
    assert store.purge_old(months=12, now=soon) == {"shifts": 0, "datasets": 0, "audit": 0}      # свежие данные целы
    late = soon + timedelta(days=30 * 14)
    res = store.purge_old(months=12, now=late)
    assert res["shifts"] == 2 and res["datasets"] == 1                        # загруженный набор удалён целиком
    left = store.list_datasets()
    assert list(left["id"]) == ["basic"]                                      # встроенный остался
    assert len(store.load_results("basic")) == 1


def test_monthly_purge_runs_once_per_30_days(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from config import LOCAL_TZ
    _two_sets(tmp_path, monkeypatch)
    t0 = datetime(2026, 11, 29, tzinfo=LOCAL_TZ)
    assert store.run_monthly_purge(now=t0) is not None                       # первый запуск
    assert store.run_monthly_purge(now=t0 + timedelta(days=10)) is None      # рано
    assert store.run_monthly_purge(now=t0 + timedelta(days=31)) is not None  # прошёл месяц
    monkeypatch.setenv("KDR_RETENTION_MONTHS", "0")
    assert store.purge_old(now=t0 + timedelta(days=900)) == {"shifts": 0, "datasets": 0, "audit": 0}   # выключено
