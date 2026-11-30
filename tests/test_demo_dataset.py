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


def _hm(minutes_from_midnight: int) -> str:
    return f"{minutes_from_midnight // 60:02d}:{minutes_from_midnight % 60:02d}"


def _random_shift(rng, idx):
    """Случайная смена: другое число гнёзд и цикл, 0-3 простоя, иногда потеря связи; перерыв 12:00-12:30."""
    cav = rng.choice([1, 2, 3, 4, 6, 8])
    ideal = rng.choice([12, 18, 24, 30, 45, 60])
    windows = [(480, 720), (750, 960)]                       # до перерыва и после него (минуты от полуночи)
    marks = []                                               # (начало, конец, состояние) внутри окон
    for w0, w1 in windows:
        for _ in range(rng.randint(0, 2)):
            a = rng.randrange(w0, w1 - 20, 5)
            b = a + rng.randrange(5, 20, 5)
            if all(b <= m0 or a >= m1 for m0, m1, _ in marks):
                marks.append((a, b, rng.choice(["STOP", "STOP", "NO_SIGNAL"])))
    marks.sort()
    states, cur = [], 480
    for a, b, st in marks:
        if a > cur:
            states.append((_hm(cur), _hm(a), "RUN"))
        states.append((_hm(a), _hm(b), st))
        cur = b
    # перерыв: если он попадает в промежуток RUN, режем его
    out = []
    for a, b, st in states + ([(_hm(cur), "16:00", "RUN")] if cur < 960 else []):
        a_m, b_m = int(a[:2]) * 60 + int(a[3:]), int(b[:2]) * 60 + int(b[3:])
        if st == "RUN" and a_m < 720 < b_m:
            out += [(a, "12:00", "RUN"), ("12:00", "12:30", "BREAK"), ("12:30", b, "RUN")]
        elif st == "RUN" and a_m < 750 and b_m > 720:
            out += [(a, "12:00", "RUN")] if a_m < 720 else []
            out += [("12:00", "12:30", "BREAK")] + ([("12:30", b, "RUN")] if b_m > 750 else [])
        else:
            out.append((a, b, st))
    if not any(st == "BREAK" for _, _, st in out):
        out.append(("12:00", "12:30", "BREAK"))
        out.sort(key=lambda x: x[0])
    return dict(m=f"M-{idx}", s=f"R{idx}", day=10 + idx % 5, product="Изделие", ideal=ideal, cav=cav,
                target=rng.randint(800, 3000), produced_cycles=(ideal, ideal + rng.choice([0, 3, 6])),
                states=out, rejected=rng.randint(10, 80), msgs=[], notes=[])


def test_random_shifts_match_hand_calculation(tmp_path, monkeypatch):
    """20 случайных смен с другими станками, гнёздами и циклами: программа считает так же, как формулы из задания."""
    import random
    rng = random.Random(2026)
    shifts = []
    for i in range(20):
        sh = _random_shift(rng, i)
        # перерыв в состояниях должен совпадать с 12:00-12:30; уберём пересечения с простоями
        if all(not (a < "12:30" and b > "12:00" and st != "BREAK") for a, b, st in sh["states"]):
            shifts.append(sh)
    assert len(shifts) >= 8
    monkeypatch.setattr(gen, "SHIFTS", shifts)
    monkeypatch.setattr(gen, "OUT", tmp_path / "rnd")
    expected = gen.build()
    data = load_data(gen.OUT)
    checked = 0
    for (m, s), exp in expected.items():
        r = compute_shift_oee(data, m, s)
        assert r.stop_min == pytest.approx(exp["stop"])
        assert r.good == pytest.approx(exp["good"])
        if exp["complete"]:
            assert r.oee == pytest.approx(exp["OEE"], rel=1e-9)
            checked += 1
        else:
            assert r.oee is None
    assert checked >= 4
