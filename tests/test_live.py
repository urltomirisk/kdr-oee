"""Онлайн-режим: поток событий даёт тот же итог, что пакетный расчёт, и ловит ранние признаки."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analytics import detect_slow_series  # noqa: E402
from data_loader import load_data  # noqa: E402
from live import Replay, build_events  # noqa: E402
from oee_calc import compute_shift_oee  # noqa: E402

DATA = ROOT / "data"
CASES = [("basic", "TPA-01", "S01"), ("unseen", "TPA-01", "S11"), ("unseen", "TPA-02", "S12")]
_JURY_FILE = DATA / "jury" / "slow_series.csv"      # ответы жюри в публичный репозиторий не входят
NO_JURY = pytest.mark.skipif(not _JURY_FILE.exists(), reason="нет data/jury (ответы жюри не публикуются)")
SLOW = pd.read_csv(_JURY_FILE, encoding="utf-8-sig") if _JURY_FILE.exists() else None


def _replay(folder, machine, shift, step_s=60):
    r = Replay(load_data(DATA / folder), machine, shift, mode="mock")
    while not r.done:
        r.jump_to(r.sim_s + step_s)
    return r


@pytest.mark.parametrize("folder,machine,shift", CASES)
def test_live_final_equals_batch(folder, machine, shift):
    data = load_data(DATA / folder)
    batch = compute_shift_oee(data, machine, shift)
    r = _replay(folder, machine, shift)
    s = r.state.snapshot(r.sim_ts)
    assert s.finished
    assert s.availability == pytest.approx(batch.availability)
    assert s.performance == pytest.approx(batch.performance)
    assert s.quality == pytest.approx(batch.quality)
    assert s.oee == pytest.approx(batch.oee)
    assert s.produced == batch.produced


def test_s01_live_oee_is_76_at_the_end():
    r = _replay("basic", "TPA-01", "S01")
    assert r.state.snapshot(r.sim_ts).oee == pytest.approx(0.76)


def test_events_are_ordered_and_complete():
    ev = build_events(load_data(DATA / "basic"), "TPA-01", "S01")
    assert [e.ts for e in ev] == sorted(e.ts for e in ev)
    kinds = [e.kind for e in ev]
    assert kinds[0] == "shift_start" and kinds[-1] == "shift_end"
    assert kinds.count("cycle") == 720 and kinds.count("message") == 2 and kinds.count("note") == 2


@NO_JURY
@pytest.mark.parametrize("folder,machine,shift", CASES)
def test_slow_series_live_batch_and_jury_agree(folder, machine, shift):
    data = load_data(DATA / folder)
    sh = data.for_shift("shifts", machine, shift).iloc[0]
    batch = detect_slow_series(data.for_shift("cycles", machine, shift), sh.ideal_cycle_s)
    jury = SLOW[SLOW.shift_id == shift].reset_index(drop=True)
    assert list(batch.first_cycle) == list(jury.first_cycle)
    assert list(batch.last_cycle) == list(jury.last_cycle)
    assert list(batch.minimum_cycle_s) == list(jury.minimum_cycle_s)
    r = _replay(folder, machine, shift)
    live = r.state.slow_series
    assert [x["first_no"] for x in live] == list(jury.first_cycle)
    assert [x["last_no"] for x in live] == list(jury.last_cycle)


def test_slow_series_explain_the_whole_performance_loss_s01():
    data = load_data(DATA / "basic")
    res = compute_shift_oee(data, "TPA-01", "S01")
    ser = detect_slow_series(data.for_shift("cycles", "TPA-01", "S01"), 30)
    assert ser.lost_min.sum() == pytest.approx(res.loss_speed_min) == pytest.approx(40)


def test_midshift_view_during_first_stop():
    r = Replay(load_data(DATA / "basic"), "TPA-01", "S01", mode="mock")
    r.jump_to(105 * 60)                       # 09:45 — станок остановлен 5 минут
    s = r.state.snapshot(r.sim_ts)
    assert s.status == "ОСТАНОВЛЕН" and s.state_for_min == pytest.approx(5)
    assert s.stop_min == pytest.approx(5) and s.oee is None and s.quality is None
    texts = [a.text for a in r.state.alerts]
    assert any("Остановка с" in t and "09:40" in t for t in texts)
    assert any("поломка" in t and "предварительно" in t for t in texts)      # ИИ по одному сообщению


def test_long_stop_note_and_ai_alerts_in_s01():
    r = _replay("basic", "TPA-01", "S01")
    keys = {a.key for a in r.state.alerts}
    assert {"longstop-S01-D0", "longstop-S01-D2", "ai-note-S01-D0", "ai-note-S01-D2"} <= keys
    st = {x.stop_id: x for x in r.state.stops}
    assert st["S01-D0"].ai.category == "поломка" and st["S01-D2"].ai.category == "ожидание сырья"


def test_unnamed_reason_stays_unclear_in_s11():
    r = _replay("unseen", "TPA-01", "S11")
    st = {x.stop_id: x for x in r.state.stops}
    assert st["S11-D2"].ai.conflict
    assert any(a.key == "ai-note-S11-D2" and "нужно ваше решение" in a.text for a in r.state.alerts)


@pytest.mark.parametrize("folder,machine,shift", CASES)
def test_no_false_heartbeat_alarms(folder, machine, shift):
    r = _replay(folder, machine, shift, step_s=30)
    assert not [a for a in r.state.alerts if a.key.startswith("hb-")]


def test_plan_becomes_unreachable_before_the_end_in_s01():
    r = _replay("basic", "TPA-01", "S01", step_s=60)
    a = next(a for a in r.state.alerts if a.key == "plan-unreachable")
    assert a.ts < r.t_end - pd.Timedelta(minutes=30)


def test_replay_uses_wall_clock_and_pause():
    r = Replay(load_data(DATA / "basic"), "TPA-01", "S01", speed=60, mode="mock")
    r.start(); r._last_wall = 0.0
    r.tick(wall_now=10.0)                     # 10 с реального времени × 60 = 10 минут смены
    assert r.sim_s == pytest.approx(600)
    r.running = False
    r.tick(wall_now=100.0)
    assert r.sim_s == pytest.approx(600)
