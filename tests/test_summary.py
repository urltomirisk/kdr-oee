"""Тексты для мастера и отчёт руководителю."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_reasoning import classify  # noqa: E402
from data_loader import load_data  # noqa: E402
from decisions import minutes_by_reason, resolve_categories  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402
from stops import build_stops  # noqa: E402
from summary import (build_report_html, fmt_pct, pieces_losses, plan_completion,  # noqa: E402
                     stops_export, verdict)

DATA = ROOT / "data"


def _ctx(folder, machine, shift):
    data = load_data(DATA / folder)
    res = compute_shift_oee(data, machine, shift)
    stops = build_stops(data, machine, shift)
    ai = {s.stop_id: classify(s.message, s.note, mode="mock") for _, s in stops[stops.kind == "STOP"].iterrows()}
    resolved = resolve_categories(stops, ai, {})
    return res, resolved, minutes_by_reason(resolved)


def test_pieces_losses_add_up_to_good():
    res, _, _ = _ctx("basic", "TPA-01", "S01")
    p = pieces_losses(res)
    assert p["theoretical"] == 1800
    assert p["stops"] == pytest.approx(200) and p["speed"] == pytest.approx(160) and p["quality"] == 72
    assert p["theoretical"] - p["stops"] - p["speed"] - p["quality"] == pytest.approx(p["good"])
    assert res.value_min == pytest.approx(342) and res.value_min / res.planned_min == pytest.approx(0.76)


def test_verdict_s01_mentions_shortfall_and_main_loss():
    res, _, _ = _ctx("basic", "TPA-01", "S01")
    v = verdict(res)
    assert "не выполнен" in v and "132" in v and "остановки" in v
    assert plan_completion(res) == pytest.approx(1368 / 1500)


def test_report_html_contains_key_numbers():
    res, resolved, reasons = _ctx("basic", "TPA-01", "S01")
    html = build_report_html(res, resolved, reasons, "01.11.2026, 08:00–16:00")
    for needle in ("76,0", "1 368", "132", "поломка", "ожидание сырья", "S01"):
        assert needle in html
    assert "<script" not in html


def test_export_columns_and_pct_format():
    _, resolved, _ = _ctx("unseen", "TPA-01", "S11")
    exp = stops_export(resolved)
    assert list(exp.columns)[:3] == ["Начало", "Конец", "Минут"] and len(exp) == 2
    assert fmt_pct(0.76, 1) == "76,0 %" and fmt_pct(None) == "—"
