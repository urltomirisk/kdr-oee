"""Пункты 3, 4 и 7 задания: журнал расхождений, фиксация времени решения, сравнение станков."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decisions  # noqa: E402
import store  # noqa: E402
from conflicts import conflict_log  # noqa: E402
from data_loader import load_data  # noqa: E402
from fleet import fleet_losses, machine_comparison  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    store._INITED.clear()
    store.init_store()
    return tmp_path


def test_conflict_log_has_open_rows_on_unseen():
    data = load_data(DATA / "unseen")
    df = conflict_log(data, "unseen", mode="ml")
    assert not df.empty
    assert (df["Статус"] == "Открыто").any()


def test_machine_comparison_two_machines(db):
    store.import_folder(DATA / "unseen", "unseen", "Новые")
    data = store.load_dataset("unseen")
    mc = machine_comparison(store.load_results("unseen"), data, store.list_machines())
    assert mc is not None and len(mc) >= 2
    assert set(mc["Подключение"]) == {"не указано"}
    assert mc["OEE"].dropna().between(0, 1).all()
    pytest.importorskip("plotly")
    from charts import machine_compare_chart
    assert machine_compare_chart(mc) is not None


def test_machine_interface_is_saved(db):
    store.import_folder(DATA / "unseen", "unseen", "Новые")
    m = store.list_machines().iloc[0]
    store.save_machine(m["machine_id"], m["unit_price"], m["shifts_per_day"], m["days_per_week"], by="t",
                       interface="OPC UA")
    row = store.list_machines().set_index("machine_id").loc[m["machine_id"]]
    assert row["interface"] == "OPC UA"
    data = store.load_dataset("unseen")
    mc = machine_comparison(store.load_results("unseen"), data, store.list_machines())
    assert mc.set_index("Станок").loc[m["machine_id"], "Подключение"] == "OPC UA"
