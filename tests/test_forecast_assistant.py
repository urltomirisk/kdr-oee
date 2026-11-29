"""Прогноз потерь, рекомендации и помощник: числа сходятся с расчётом OEE (смена S01, TPA-01)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import assistant as A  # noqa: E402
import forecast as F  # noqa: E402
from ai_reasoning import classify  # noqa: E402
from analytics import detect_slow_series  # noqa: E402
from data_loader import load_data  # noqa: E402
from decisions import minutes_by_reason, resolve_categories  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402
from stops import build_stops  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def ctx():
    d = load_data(ROOT / "data" / "basic")
    res = compute_shift_oee(d, "TPA-01", "S01")
    st = build_stops(d, "TPA-01", "S01")
    ai = {r.stop_id: classify(r.message, r.note, mode="mock") for r in st[st.kind == "STOP"].itertuples()}
    rs = resolve_categories(st, ai, {})
    reasons = minutes_by_reason(rs)
    series = detect_slow_series(d.for_shift("cycles", "TPA-01", "S01"), res.ideal_cycle_s)
    a = F.Assumptions(unit_cost=500)
    return res, rs, reasons, series, a


def test_losses_add_up_to_gap_from_ideal(ctx):
    res, _, _, _, a = ctx
    t = F.money_table(res, a)
    total = t[t["Источник"] == "Всего"].iloc[0]
    assert total["Изделий за смену"] == pytest.approx(res.theoretical_max - res.good, abs=0.5)
    assert total["Смена"] == pytest.approx(total["Изделий за смену"] * 500)


def test_period_factors(ctx):
    res, _, _, _, _ = ctx
    a = F.Assumptions(unit_cost=100, shifts_per_day=3, days_per_week=7)
    f = a.factors()
    assert f["week"] == 21 and f["year"] == 21 * 52 and f["month"] == pytest.approx(21 * 52 / 12)
    w = F.defect_what_if(res, 0.07, a)
    assert w["scrap_shift"] == pytest.approx(res.produced * 0.07)
    assert w["week"] == pytest.approx(w["scrap_shift"] * 100 * 21)


def test_scenario_and_recommendations(ctx):
    res, rs, reasons, series, a = ctx
    sc = F.scenario(res, a, stops_cut=0.5, speed_cut=0.0, defect_share=None)
    assert sc["pieces_shift"] == pytest.approx(100.0)            # остановки = 200 шт за смену
    recs = F.recommendations(res, reasons, series, a, unconfirmed=2)
    titles = " ".join(r.title for r in recs)
    assert "поломка" in titles and "брак" in titles.lower() and "Подтвердить" in titles
    assert recs == sorted(recs, key=lambda r: -r.pieces_per_shift)


def test_money_format():
    assert F.fmt_money(123456).replace("\xa0", " ") == "123 456 тг"
    assert F.fmt_money(2_500_000) == "2,50 млн тг"
    assert F.fmt_money(None) == "—"


def test_assistant_answers_from_numbers(ctx):
    res, rs, reasons, series, a = ctx
    f = A.Facts(res, reasons, rs, series, F.recommendations(res, reasons, series, a, 0), a)
    plan = A.answer("Почему не выполнен план?", f, use_llm=False)[0].replace("\xa0", " ")
    assert "1 368" in plan and "132" in plan
    stops = A.answer("Какая главная причина простоев?", f, use_llm=False)[0].replace("\xa0", " ")
    assert "поломка" in stops and "30" in stops
    brak = A.answer("Сколько потеряли на браке?", f, use_llm=False)[0]
    assert "72" in brak and "5,0" in brak
    assert "76,0" in A.answer("Как посчитан OEE?", f, use_llm=False)[0]
    assert "год" in A.answer("Сколько это стоит за год?", f, use_llm=False)[0]
    assert "не разобрал" in A.answer("расскажи анекдот", f, use_llm=False)[0]
    for q in A.SUGGESTIONS:                                       # все подсказки получают содержательный ответ
        assert "не разобрал" not in A.answer(q, f, use_llm=False)[0]
