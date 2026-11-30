"""Сверка расчёта программы с ответами, выписанными вручную (набор data/demo из tools/make_demo_data.py)."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import store  # noqa: E402
from ai_reasoning import classify  # noqa: E402
from data_loader import load_data  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402

spec = importlib.util.spec_from_file_location("make_demo_data", ROOT / "tools" / "make_demo_data.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)
EXPECTED = gen.build()


@pytest.mark.parametrize("key", list(EXPECTED))
def test_program_matches_hand_calculation(key):
    exp = EXPECTED[key]
    r = compute_shift_oee(load_data(gen.OUT), *key)
    assert r.planned_min == pytest.approx(exp["planned"])
    assert r.stop_min == pytest.approx(exp["stop"])
    assert r.produced == pytest.approx(exp["produced"])
    assert r.good == pytest.approx(exp["good"])
    assert r.shortfall == pytest.approx(exp["shortfall"])
    if exp["complete"]:
        assert r.availability == pytest.approx(exp["A"])
        assert r.performance == pytest.approx(exp["P"])
        assert r.quality == pytest.approx(exp["Q"])
        assert r.oee == pytest.approx(exp["OEE"])
    else:
        assert r.oee is None and r.availability is None      # нет связи: честно не считаем


def test_saved_results_equal_hand_calculation(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    store._INITED.clear()
    store.init_store()
    store.import_folder(gen.OUT, "demo", "Демо")
    df = store.load_results("demo").set_index(["machine_id", "shift_id"])
    for key, exp in EXPECTED.items():
        row = df.loc[key]
        assert int(row["good"]) == exp["good"]
        if exp["complete"]:
            assert float(row["oee"]) == pytest.approx(exp["OEE"])
        else:
            assert not bool(row["complete"])


def test_ml_adds_value_on_unusual_phrase():
    pytest.importorskip("sklearn")                    # без scikit-learn режим «модель» работает как правила
    msg, note = "Цикл остановлен", "Заело выталкиватели, разбирали узел."
    assert classify(msg, note, mode="ml").category == "поломка"
    assert classify(msg, note, mode="mock").category == "иное"
