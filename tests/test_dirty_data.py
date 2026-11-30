"""Нестандартные и испорченные файлы: приложение не падает, а читает их верно или объясняет проблему."""
import shutil
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_loader import DataLoadError, load_data  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402

BASIC = Path(__file__).resolve().parents[1] / "data" / "basic"


def make(tmp_path, edit=None, raw=None):
    d = tmp_path / "d"
    d.mkdir()
    for f in BASIC.glob("*.csv"):
        if raw:
            (d / f.name).write_bytes(raw(f))
            continue
        df = pd.read_csv(f, encoding="utf-8-sig")
        if edit and f.stem in edit:
            df = edit[f.stem](df)
        df.to_csv(d / f.name, index=False, encoding="utf-8-sig")
    return d


def oee(d):
    return compute_shift_oee(load_data(d), "TPA-01", "S01")


def test_baseline_is_76(tmp_path):
    assert oee(make(tmp_path)).oee == pytest.approx(0.76)


def test_excel_russian_csv_semicolon_cp1251(tmp_path):
    d = make(tmp_path, raw=lambda f: f.read_text(encoding="utf-8-sig").replace(",", ";").encode("cp1251", errors="replace"))
    assert oee(d).oee == pytest.approx(0.76)


def test_semicolon_utf8(tmp_path):
    d = make(tmp_path, raw=lambda f: f.read_text(encoding="utf-8-sig").replace(",", ";").encode("utf-8-sig"))
    assert oee(d).oee == pytest.approx(0.76)


def test_day_first_dates(tmp_path):
    def conv(df):
        for c in ("start", "end"):
            df[c] = pd.to_datetime(df[c]).dt.strftime("%d.%m.%Y %H:%M:%S")
        return df
    d = make(tmp_path, edit={"states": conv})
    r = compute_shift_oee(load_data(d), "TPA-01", "S01")      # состояния без смещения читаются как местное время
    assert r.stop_min == pytest.approx(50)


def test_naive_times_are_local(tmp_path):
    def strip(df):
        for c in ("start", "end"):
            df[c] = df[c].str[:19]
        return df
    d = make(tmp_path, edit={"states": strip, "shifts": strip})
    assert oee(d).stop_min == pytest.approx(50)


def test_duplicates_are_dropped_with_warning(tmp_path):
    d = make(tmp_path, edit={"states": lambda df: pd.concat([df, df.iloc[[1]]]),
                             "shifts": lambda df: pd.concat([df, df])})
    data = load_data(d)
    assert len(data["shifts"]) == 1 and len(data["states"]) == len(load_data(BASIC)["states"])
    assert any("повтор" in w for w in data.warnings)
    assert compute_shift_oee(data, "TPA-01", "S01").stop_min == pytest.approx(50)


def test_states_outside_shift_window_explained(tmp_path):
    def shift(df):
        for c in ("start", "end"):
            df[c] = (pd.to_datetime(df[c]) + pd.Timedelta(days=3)).map(lambda t: t.isoformat())
        return df
    d = make(tmp_path, edit={"states": shift})
    with pytest.raises(DataLoadError, match="внутри времени смены"):
        oee(d)


@pytest.mark.parametrize("drop", ["messages", "notes", "cycles", "planned_breaks"])
def test_optional_files_may_be_missing(tmp_path, drop):
    d = make(tmp_path)
    (d / f"{drop}.csv").unlink()
    data = load_data(d)
    assert data.warnings and compute_shift_oee(data, "TPA-01", "S01").oee == pytest.approx(0.76)


def test_missing_required_column_message(tmp_path):
    d = make(tmp_path, edit={"shifts": lambda df: df.drop(columns=["ideal_cycle_s"])})
    with pytest.raises(DataLoadError, match="ideal_cycle_s"):
        load_data(d)
