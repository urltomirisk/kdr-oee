"""Обученный классификатор текста: качество на новых фразах и совместимость с эталонами жюри."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import textmodel  # noqa: E402
from ai_reasoning import _guess, _guess_text, classify, effective_category  # noqa: E402
from data_loader import load_data  # noqa: E402
from stops import build_stops  # noqa: E402

pytestmark = pytest.mark.skipif(not textmodel.available(), reason="scikit-learn не установлен")
DATA = ROOT / "data"


def test_holdout_accuracy_is_high_and_beats_rules():
    rep = textmodel.evaluate_holdout()
    assert rep["n"] >= 50 and rep["accuracy"] >= 0.85
    df = pd.read_csv(textmodel.HOLDOUT_PATH, encoding="utf-8-sig")
    rules = sum((_guess(t)[0] or textmodel.NO_CAUSE) == l for t, l in zip(df.text, df.label)) / len(df)
    hybrid = sum((_guess_text(t, True)[0] or textmodel.NO_CAUSE) == l for t, l in zip(df.text, df.label)) / len(df)
    assert hybrid > rules + 0.15                      # модель заметно расширяет правила


def test_model_understands_phrase_rules_miss():
    assert _guess("Наладчик выставлял режимы под новое изделие")[0] is None          # правила молчат
    r = classify("Станок встал", "Наладчик выставлял режимы под новое изделие", mode="ml")
    assert r.category == "переналадка" and not r.conflict and r.engine == "ml"
    assert "классификатор текста" in r.explanation


def test_ml_mode_keeps_jury_answers():
    ans = pd.read_csv(DATA / "jury" / "stop_answers.csv", encoding="utf-8-sig") if (DATA / "jury").exists() else None
    cases = [("basic", "TPA-01", "S01"), ("unseen", "TPA-01", "S11"), ("unseen", "TPA-02", "S12")]
    for folder, machine, shift in cases:
        stops = build_stops(load_data(DATA / folder), machine, shift)
        for _, s in stops[stops.kind == "STOP"].iterrows():
            ml = effective_category(classify(s.message, s.note, mode="ml"))
            assert ml == effective_category(classify(s.message, s.note, mode="mock"))   # правила не испорчены моделью
            if ans is not None:
                assert ml == ans[ans.state_id == s.stop_id].iloc[0].expected


def test_contradiction_and_empty_text_still_handled():
    r = classify("Перегрев цилиндра", "Ждали гранулу, привезли позже", mode="ml")
    assert r.conflict
    r = classify("Цикл остановлен", "При передаче смены причину не зафиксировали.", mode="ml")
    assert r.conflict and r.category == "иное"
    assert textmodel.predict("") is None


def test_model_cached_file_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(textmodel, "MODEL_PATH", tmp_path / "m.joblib")
    monkeypatch.setattr(textmodel, "_MODEL", None)
    m = textmodel.get_model()                         # файла нет: обучает и сохраняет
    assert (tmp_path / "m.joblib").exists()
    monkeypatch.setattr(textmodel, "_MODEL", None)
    assert textmodel.get_model().classes_.tolist() == m.classes_.tolist()    # второй раз читает файл
