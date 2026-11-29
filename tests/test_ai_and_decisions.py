"""ИИ-модуль (mock) на эталонах жюри + сохранение выбора мастера и пересчёт минут."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_reasoning import classify, classify_mock, effective_category, _parse_llm_json  # noqa: E402
from data_loader import load_data  # noqa: E402
from decisions import (load_decisions, minutes_by_reason, resolve_categories,  # noqa: E402
                       save_decision)
from oee_calc import compute_shift_oee  # noqa: E402
from stops import build_stops  # noqa: E402

DATA = ROOT / "data"
_JURY_FILE = DATA / "jury" / "stop_answers.csv"      # ответы жюри в публичный репозиторий не входят
NO_JURY = pytest.mark.skipif(not _JURY_FILE.exists(), reason="нет data/jury (ответы жюри не публикуются)")
ANS = pd.read_csv(_JURY_FILE, encoding="utf-8-sig") if _JURY_FILE.exists() else None
CASES = [("basic", "TPA-01", "S01"), ("unseen", "TPA-01", "S11"), ("unseen", "TPA-02", "S12")]


@NO_JURY
@pytest.mark.parametrize("folder,machine,shift", CASES)
def test_stops_match_jury_answers(folder, machine, shift):
    stops = build_stops(load_data(DATA / folder), machine, shift)
    exp = ANS[ANS.shift_id == shift].set_index("state_id")
    for _, s in stops[stops.kind == "STOP"].iterrows():
        e = exp.loc[s.stop_id]
        assert s.minutes == e.minutes
        assert s.message_id == e.message_id and s.note_id == e.note_id
        res = classify(s.message, s.note, mode="mock")
        assert effective_category(res) == e.expected, (s.stop_id, s.message, s.note, res)


def test_contradiction_is_flagged():
    r = classify_mock("Перегрев цилиндра", "Ждали гранулу, биг-бэг привезли позже.")
    assert r.conflict and "уточн" in r.explanation.lower()


def test_empty_records_need_clarification():
    r = classify_mock("", "")
    assert r.conflict


def test_json_contract_has_exactly_three_keys():
    import json
    obj = json.loads(classify_mock("Нижний уровень в бункере", "").to_json())
    assert set(obj) == {"category", "explanation", "conflict"} and obj["category"] == "ожидание сырья"


def test_llm_bad_output_rejected():
    with pytest.raises(Exception):
        _parse_llm_json('{"category": "что-то", "explanation": "x", "conflict": false}')
    ok = _parse_llm_json('Вот ответ: {"category": "поломка", "explanation": "ок", "conflict": "false"}')
    assert ok.category == "поломка" and ok.conflict is False


def test_master_correction_moves_minutes_keeps_total_and_oee(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    data = load_data(DATA / "basic")
    stops = build_stops(data, "TPA-01", "S01")
    ai = {s.stop_id: classify(s.message, s.note, mode="mock") for _, s in stops.iterrows()}

    before = minutes_by_reason(resolve_categories(stops, ai, {})).set_index("category").minutes
    assert before["поломка"] == 30 and before["ожидание сырья"] == 20

    save_decision("TPA-01", "S01", "S01-D0", "переналадка", ai["S01-D0"].category)
    dec = load_decisions("TPA-01", "S01")           # «после перезапуска»
    assert dec["S01-D0"]["status"] == "corrected"
    after = minutes_by_reason(resolve_categories(stops, ai, dec)).set_index("category").minutes
    assert after["переналадка"] == 30 and after["поломка"] == 0
    assert after.sum() == before.sum() == 50                          # простой не изменился
    assert compute_shift_oee(data, "TPA-01", "S01").oee == pytest.approx(0.76)


def test_bad_category_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        save_decision("TPA-01", "S01", "S01-D0", "космос", "поломка")
