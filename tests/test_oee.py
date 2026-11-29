"""Сверка расчёта с эталонами жюри (data/jury/shift_answers.csv)."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_loader import DataLoadError, load_data  # noqa: E402
from oee_calc import compute_shift_oee, run_control_check  # noqa: E402

DATA = ROOT / "data"
_JURY_FILE = DATA / "jury" / "shift_answers.csv"      # ответы жюри в публичный репозиторий не входят
NO_JURY = pytest.mark.skipif(not _JURY_FILE.exists(), reason="нет data/jury (ответы жюри не публикуются)")
ANSWERS = pd.read_csv(_JURY_FILE, encoding="utf-8-sig").set_index("shift_id") if _JURY_FILE.exists() else None

CASES = [("basic", "TPA-01", "S01"), ("unseen", "TPA-01", "S11"), ("unseen", "TPA-02", "S12")]


def test_control_s01_is_exactly_76():
    r = run_control_check()
    assert round(r.oee * 100, 6) == 76.0
    assert r.shortfall == 132 and r.rejected == 72 and r.good == 1368


@NO_JURY
@pytest.mark.parametrize("folder,machine,shift", CASES)
def test_against_jury_answers(folder, machine, shift):
    r = compute_shift_oee(load_data(DATA / folder), machine, shift)
    ans = ANSWERS.loc[shift]
    assert r.planned_min == ans.planned_min
    assert r.stop_min == ans.confirmed_stop_min
    assert r.unknown_min == ans.unknown_min
    assert r.produced == ans.observed_units and r.rejected == ans.observed_rejects
    assert r.availability * 100 == pytest.approx(ans.A_pct, abs=1e-3)
    assert r.performance * 100 == pytest.approx(ans.P_pct, abs=1e-3)
    assert r.quality * 100 == pytest.approx(ans.Q_pct, abs=1e-3)
    assert r.oee * 100 == pytest.approx(ans.OEE_pct, abs=1e-3)


def test_missing_column_gives_clear_error(tmp_path):
    for f in (DATA / "basic").glob("*.csv"):
        (tmp_path / f.name).write_bytes(f.read_bytes())
    df = pd.read_csv(tmp_path / "shifts.csv", encoding="utf-8-sig").drop(columns=["ideal_cycle_s"])
    df.to_csv(tmp_path / "shifts.csv", index=False)
    with pytest.raises(DataLoadError, match="ideal_cycle_s"):
        load_data(tmp_path)


def test_optional_file_missing_is_only_warning(tmp_path):
    for f in (DATA / "basic").glob("*.csv"):
        if f.name != "notes.csv":
            (tmp_path / f.name).write_bytes(f.read_bytes())
    d = load_data(tmp_path)
    assert d["notes"].empty and any("notes.csv" in w for w in d.warnings)
    assert compute_shift_oee(d, "TPA-01", "S01").oee == pytest.approx(0.76)
