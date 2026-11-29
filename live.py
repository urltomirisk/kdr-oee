"""Онлайн-режим: эмулятор станка и «живая» смена.

Станок передаёт в OEE-систему не выгрузку целиком, а поток событий в порядке их возникновения:
цикл завершён, состояние изменилось, сообщение контроллера, заметка мастера, сводка ОТК.
`build_events` превращает CSV смены в такой поток (эмулятор), `LiveShiftState` принимает события
по одному и на каждом шаге пересчитывает OEE «на текущий момент», ищет ранние признаки проблем и
строит прогноз выпуска. В пилоте источник заменяется приёмником реальных сигналов (MQTT/OPC UA/HTTP):
движок `LiveShiftState.apply(event)` остаётся тем же.

Ранние признаки (правила, объяснимые мастеру; обучаемая модель потребует истории реальных отказов):
  * замедление цикла — серия подряд идущих циклов дольше нормы;
  * затянувшаяся остановка без названной причины;
  * потеря связи / «станок работает, но циклы не приходят»;
  * прогноз выпуска: «план под угрозой» и «план уже недостижим даже при идеальной работе».
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd

from ai_reasoning import AIResult, classify, effective_category
from analytics import is_slow
from config import (CAT_CLARIFY, FORECAST_MIN_ELAPSED_MIN, HEARTBEAT_CYCLES, HEARTBEAT_MIN_S,
                    LONG_STOP_MIN, RATE_WINDOW_S, SLOW_MIN_CYCLES)
from data_loader import DataLoadError, ShiftData, get_shift_row

PRIORITY = {"shift_start": -1, "cycle": 0, "state": 1, "message": 2, "note": 3, "quality": 4, "shift_end": 5}
STATE_TITLE = {"RUN": "РАБОТАЕТ", "STOP": "ОСТАНОВЛЕН", "BREAK": "ПЕРЕРЫВ", "NO_SIGNAL": "НЕТ СВЯЗИ"}


# ------------------------------------------------------------------ события
@dataclass
class Event:
    ts: pd.Timestamp
    kind: str            # shift_start | cycle | state | message | note | quality | shift_end
    data: dict


def build_events(data: ShiftData, machine_id: str, shift_id: str) -> List[Event]:
    """Эмулятор одного ТПА: превращает файлы смены в упорядоченный поток событий."""
    row = get_shift_row(data, machine_id, shift_id)
    if row is None:
        raise DataLoadError(f"Смена {shift_id} станка {machine_id} не найдена.")
    ev: List[Event] = [Event(row["start"], "shift_start", {
        "end": row["end"], "planned_seconds": float(row["planned_seconds"]),
        "ideal_cycle_s": float(row["ideal_cycle_s"]), "cavities": int(row["active_cavities"]),
        "target_good": float(row["target_good"]), "product": str(row.get("product", ""))})]

    for _, s in data.for_shift("states", machine_id, shift_id).iterrows():
        ev.append(Event(s["start"], "state", {"state": s["state"], "record_id": s["record_id"], "end": s["end"]}))
    for _, c in data.for_shift("cycles", machine_id, shift_id).iterrows():
        ev.append(Event(c["end"], "cycle", {"cycle_no": int(c["cycle_no"]), "duration_s": float(c["duration_s"]),
                                            "produced": float(c["produced"])}))
    for _, m in data.for_shift("messages", machine_id, shift_id).iterrows():
        ev.append(Event(m["time"], "message", {"record_id": m["record_id"], "message": m["message"].strip()}))
    for _, n in data.for_shift("notes", machine_id, shift_id).iterrows():
        # мастер пишет заметку, когда причина выяснена, — момент поступления = конец наблюдения
        ev.append(Event(n["end"], "note", {"record_id": n["record_id"], "comment": n["comment"].strip(),
                                           "start": n["start"], "end": n["end"]}))
    q = data.for_shift("quality", machine_id, shift_id)
    if not q.empty:
        ev.append(Event(row["end"], "quality", {"produced": float(q.iloc[0]["produced"]),
                                                "rejected": float(q.iloc[0]["rejected"]),
                                                "scope": str(q.iloc[0]["scope"])}))
    ev.append(Event(row["end"], "shift_end", {}))
    order = sorted(enumerate(ev), key=lambda p: (p[1].ts, PRIORITY[p[1].kind], p[0]))
    return [e for _, e in order]


def describe(ev: Event) -> str:
    d = ev.data
    if ev.kind == "state":
        return {"RUN": "Станок запущен", "STOP": "Станок остановлен", "BREAK": "Плановый перерыв",
                "NO_SIGNAL": "Связь со станком потеряна"}.get(d["state"], d["state"])
    if ev.kind == "cycle":
        return f"Цикл № {d['cycle_no']}: {d['duration_s']:.0f} с, +{d['produced']:.0f} шт"
    if ev.kind == "message":
        return f"Сообщение станка: «{d['message']}»"
    if ev.kind == "note":
        return f"Заметка мастера: «{d['comment']}»"
    if ev.kind == "quality":
        return f"Сводка ОТК: выпущено {d['produced']:.0f}, брак {d['rejected']:.0f}"
    if ev.kind == "shift_start":
        return "Смена началась"
    return "Смена закончилась"


# ------------------------------------------------------------------ состояние смены
@dataclass
class Alert:
    ts: pd.Timestamp
    level: str           # critical | warning | info | ok
    key: str
    text: str


@dataclass
class LiveStop:
    stop_id: str
    start: pd.Timestamp
    end: Optional[pd.Timestamp] = None
    message: str = ""
    note: str = ""
    ai: Optional[AIResult] = None
    ai_prev_category: Optional[str] = None

    def minutes(self, now: pd.Timestamp) -> float:
        return ((self.end or now) - self.start).total_seconds() / 60.0


@dataclass
class LiveSnapshot:
    now: pd.Timestamp
    status: str
    state_for_min: float
    progress: float
    elapsed_min: float
    run_min: float
    stop_min: float
    break_min: float
    unknown_min: float
    produced: float
    availability: Optional[float]
    performance: Optional[float]
    ap: Optional[float]               # A × P — «OEE без учёта качества» (брак известен после ОТК)
    quality: Optional[float]
    oee: Optional[float]
    good: Optional[float]
    target_good: float
    forecast_produced: Optional[float]
    max_possible: float
    needed_rate_h: Optional[float]
    ideal_rate_h: float
    recent_rate_h: Optional[float]
    finished: bool


class LiveShiftState:
    def __init__(self, machine_id: str, shift_id: str, mode: Optional[str] = None):
        self.machine_id, self.shift_id, self.mode = machine_id, shift_id, mode
        self.t0 = self.t_end = None
        self.planned_s = self.ideal_cycle_s = self.ipp = self.target = 0.0
        self.cavities = 1
        self.product = ""
        self.state: Optional[str] = None
        self.state_id = ""
        self.since: Optional[pd.Timestamp] = None
        self.acc: Dict[str, float] = {"RUN": 0.0, "STOP": 0.0, "BREAK": 0.0, "NO_SIGNAL": 0.0}
        self.intervals: List[tuple] = []        # (record_id, state, start, end) — закрытые
        self.cycles: List[tuple] = []           # (no, ts, duration_s, produced)
        self.produced = 0.0
        self.last_cycle_ts: Optional[pd.Timestamp] = None
        self.stops: List[LiveStop] = []
        self.current_stop: Optional[LiveStop] = None
        self.slow_closed: List[dict] = []
        self.slow_cur: Optional[dict] = None
        self.alerts: List[Alert] = []
        self._keys: set = set()
        self.log: List[tuple] = []              # (ts, kind, text)
        self.quality_summary: Optional[dict] = None
        self.finished = False

    # ---------------------------------------------------------- служебное
    def _alert(self, ts, level: str, key: str, text: str) -> None:
        if key in self._keys:
            return
        self._keys.add(key)
        self.alerts.append(Alert(ts, level, key, text))

    def _classify(self, stop: LiveStop) -> None:
        stop.ai_prev_category = effective_category(stop.ai) if stop.ai else None
        stop.ai = classify(stop.message, stop.note, mode=self.mode)

    def _close_state(self, ts) -> None:
        if self.state is not None:
            self.acc[self.state] += (ts - self.since).total_seconds()
            self.intervals.append((self.state_id, self.state, self.since, ts))
            if self.state == "STOP" and self.current_stop is not None:
                self.current_stop.end = ts
                self.current_stop = None

    def _close_slow(self, ts) -> None:
        cur = self.slow_cur
        if cur and cur["n"] >= SLOW_MIN_CYCLES:
            self.slow_closed.append(dict(cur))
            self._alert(ts, "info", f"slow-end-{cur['first_no']}",
                        f"Темп восстановился. Замедление длилось {(cur['end'] - cur['start']).total_seconds() / 60:.0f} мин, "
                        f"потеряно около {cur['excess_s'] / 60:.0f} мин рабочего времени.")
        self.slow_cur = None

    @property
    def slow_series(self) -> List[dict]:
        out = list(self.slow_closed)
        if self.slow_cur and self.slow_cur["n"] >= SLOW_MIN_CYCLES:
            out.append(dict(self.slow_cur))
        return out

    # ---------------------------------------------------------- приём события
    def apply(self, ev: Event) -> None:
        d, ts = ev.data, ev.ts
        if ev.kind == "shift_start":
            self.t0, self.t_end = ts, d["end"]
            self.planned_s, self.ideal_cycle_s = d["planned_seconds"], d["ideal_cycle_s"]
            self.cavities, self.target, self.product = d["cavities"], d["target_good"], d["product"]
            self.ipp = self.ideal_cycle_s / self.cavities
        elif ev.kind == "state":
            prev = self.state
            self._close_state(ts)
            self.state, self.state_id, self.since = d["state"], d["record_id"], ts
            if self.state == "STOP":
                stop = LiveStop(stop_id=d["record_id"], start=ts)
                self.stops.append(stop)
                self.current_stop = stop
                self._alert(ts, "warning", f"stop-{stop.stop_id}",
                            f"Остановка с {ts:%d.%m %H:%M}. Станок не работает — укажите причину.")
            elif self.state == "NO_SIGNAL":
                self._alert(ts, "critical", f"nosig-{d['record_id']}",
                            "Связь со станком потеряна: данные не поступают, OEE временно не считается.")
            elif prev == "NO_SIGNAL" and self.state == "RUN":
                self._alert(ts, "ok", f"sigok-{d['record_id']}", "Связь со станком восстановлена.")
        elif ev.kind == "cycle":
            no, dur, pcs = d["cycle_no"], d["duration_s"], d["produced"]
            self.cycles.append((no, ts, dur, pcs))
            self.produced += pcs
            self.last_cycle_ts = ts
            if is_slow(dur, self.ideal_cycle_s):
                cur = self.slow_cur
                if cur and no == cur["last_no"] + 1:
                    cur.update(last_no=no, end=ts, n=cur["n"] + 1, min_d=min(cur["min_d"], dur),
                               excess_s=cur["excess_s"] + dur - self.ideal_cycle_s)
                else:
                    self._close_slow(ts)
                    cur = self.slow_cur = {"first_no": no, "last_no": no, "n": 1, "min_d": dur,
                                           "start": ts - pd.Timedelta(seconds=dur), "end": ts,
                                           "excess_s": dur - self.ideal_cycle_s, "dur": dur}
                if cur["n"] == SLOW_MIN_CYCLES:
                    lost_h = (1 / self.ideal_cycle_s - 1 / dur) * self.cavities * 3600
                    self._alert(ts, "warning", f"slow-{cur['first_no']}",
                                f"Замедление цикла: {dur:.0f} с вместо {self.ideal_cycle_s:.0f} с "
                                f"(+{(dur / self.ideal_cycle_s - 1) * 100:.0f} %). "
                                f"Станок теряет около {lost_h:.0f} шт в час — проверьте режим.")
            else:
                self._close_slow(ts)
            return                                   # циклы не засоряют журнал событий
        elif ev.kind == "message":
            stop = self.current_stop
            if stop is None:
                self.log.append((ts, "message", describe(ev) + " (вне остановки)"))
                return
            stop.message = (stop.message + " / " if stop.message else "") + d["message"]
            self._classify(stop)
            if stop.ai.conflict:
                self._alert(ts, "warning", f"ai-msg-{stop.stop_id}",
                            f"Станок сообщил «{d['message']}» — причина неясна. Ждём заметку мастера "
                            "или выберите причину сами.")
            else:
                self._alert(ts, "info", f"ai-msg-{stop.stop_id}",
                            f"ИИ предварительно: {stop.ai.category} (по сообщению станка «{d['message']}»).")
        elif ev.kind == "note":
            stop = self._match_note(d["start"], d["end"], ts)
            if stop is not None:
                stop.note = (stop.note + " / " if stop.note else "") + d["comment"]
                self._classify(stop)
                if stop.ai.conflict:
                    self._alert(ts, "warning", f"ai-note-{stop.stop_id}",
                                "С заметкой мастера причина всё ещё не ясна или записи противоречат — "
                                "нужно ваше решение.")
                else:
                    self._alert(ts, "ok", f"ai-note-{stop.stop_id}",
                                f"С учётом заметки мастера причина остановки — «{stop.ai.category}».")
        elif ev.kind == "quality":
            self.quality_summary = dict(d)
        elif ev.kind == "shift_end":
            self._close_state(ts)
            self._close_slow(ts)
            self.state, self.finished = None, True
            self._alert(ts, "info", "shift-end", "Смена закончилась. Итоговые показатели рассчитаны.")
        if ev.kind != "cycle":
            self.log.append((ts, ev.kind, describe(ev)))

    def _match_note(self, n0, n1, ts) -> Optional[LiveStop]:
        best, best_ov = None, 0.0
        for st in self.stops:
            end = st.end or ts
            ov = max((min(n1, end) - max(n0, st.start)).total_seconds(), 0.0)
            if ov > best_ov:
                best, best_ov = st, ov
        return best

    # ---------------------------------------------------------- время идёт
    def tick(self, now: pd.Timestamp) -> None:
        """Проверки, зависящие от времени (затянувшаяся остановка, тишина, прогноз)."""
        if self.t0 is None or self.finished:
            return
        stop = self.current_stop
        if stop is not None and (now - stop.start).total_seconds() >= LONG_STOP_MIN * 60:
            self._alert(stop.start + pd.Timedelta(minutes=LONG_STOP_MIN), "critical", f"longstop-{stop.stop_id}",
                        f"Остановка длится уже {LONG_STOP_MIN} мин"
                        + ("" if stop.ai is None or stop.ai.conflict else f" (предположительно: {stop.ai.category})")
                        + ". Нужна ли помощь?")
        if self.state == "RUN" and self.cycles:
            limit = max(HEARTBEAT_MIN_S, HEARTBEAT_CYCLES * self.ideal_cycle_s)
            ref = max(self.last_cycle_ts, self.since)
            if (now - ref).total_seconds() > limit:
                self._alert(now, "critical", f"hb-{len(self.cycles)}",
                            "Станок в состоянии «работа», но сигналы о циклах не приходят — проверьте связь.")
        snap = self.snapshot(now)
        if snap.max_possible < self.target:
            self._alert(now, "critical", "plan-unreachable",
                        f"План {self.target:.0f} шт стал недостижим: даже при идеальной работе до конца смены "
                        f"будет не больше ~{snap.max_possible:.0f} шт (до учёта брака).")
        elif snap.forecast_produced is not None and snap.forecast_produced < self.target:
            self._alert(now, "warning", "plan-risk",
                        f"План под угрозой: при текущем темпе к концу смены будет ~{snap.forecast_produced:.0f} шт "
                        f"при плане {self.target:.0f} (до учёта брака). До конца смены нужно "
                        f"{snap.needed_rate_h or 0:.0f} шт/час при максимуме станка {snap.ideal_rate_h:.0f} шт/час.")

    # ---------------------------------------------------------- показатели
    def snapshot(self, now: pd.Timestamp) -> LiveSnapshot:
        if self.t0 is None:
            raise DataLoadError("Смена ещё не началась.")
        now = min(max(now, self.t0), self.t_end)
        acc = dict(self.acc)
        if self.state is not None:
            acc[self.state] += (now - self.since).total_seconds()
        elapsed = (now - self.t0).total_seconds()
        run, stop, brk, unk = acc["RUN"], acc["STOP"], acc["BREAK"], acc["NO_SIGNAL"]
        planned_el = max(elapsed - brk, 0.0)
        complete = unk <= 1e-9
        a = run / planned_el if (planned_el > 0 and complete) else None
        p = self.produced * self.ipp / run if (run > 0 and complete) else None
        ap = a * p if (a is not None and p is not None) else None

        q = oee = good = None
        if self.quality_summary and complete and self.quality_summary["produced"] > 0:
            good = self.quality_summary["produced"] - self.quality_summary["rejected"]
            q = good / self.quality_summary["produced"]
            if ap is not None:
                oee = ap * q

        remaining = max(self.planned_s - planned_el, 0.0)
        rate = self.produced / planned_el if planned_el >= FORECAST_MIN_ELAPSED_MIN * 60 else None
        forecast = self.produced + rate * remaining if rate is not None else None
        max_possible = self.produced + remaining / self.ipp
        needed_h = ((self.target - self.produced) / (remaining / 3600.0)
                    if remaining > 0 and self.produced < self.target else (0.0 if remaining > 0 else None))
        window = min(RATE_WINDOW_S, elapsed)
        recent = None
        if window > 0:
            lo = now - pd.Timedelta(seconds=window)
            pcs = 0.0
            for _, cts, _, cp in reversed(self.cycles):
                if cts <= lo:
                    break
                if cts <= now:
                    pcs += cp
            recent = pcs / (window / 3600.0)

        if self.finished:
            status = "СМЕНА ЗАВЕРШЕНА"
        elif self.state is None:
            status = "ОЖИДАНИЕ СТАРТА"
        else:
            status = STATE_TITLE.get(self.state, self.state)
        total = (self.t_end - self.t0).total_seconds()
        return LiveSnapshot(
            now=now, status=status,
            state_for_min=((now - self.since).total_seconds() / 60.0 if self.state is not None else 0.0),
            progress=min(elapsed / total, 1.0) if total else 1.0, elapsed_min=elapsed / 60.0,
            run_min=run / 60.0, stop_min=stop / 60.0, break_min=brk / 60.0, unknown_min=unk / 60.0,
            produced=self.produced, availability=a, performance=p, ap=ap, quality=q, oee=oee, good=good,
            target_good=self.target, forecast_produced=forecast, max_possible=max_possible,
            needed_rate_h=needed_h, ideal_rate_h=3600.0 / self.ipp, recent_rate_h=recent,
            finished=self.finished)

    # ---------------------------------------------------------- таблицы для интерфейса
    def states_df(self, now: pd.Timestamp) -> pd.DataFrame:
        rows = [{"record_id": r, "state": s, "start": a, "end": b} for r, s, a, b in self.intervals]
        if self.state is not None and now > self.since:
            rows.append({"record_id": self.state_id, "state": self.state, "start": self.since,
                         "end": min(now, self.t_end)})
        return pd.DataFrame(rows, columns=["record_id", "state", "start", "end"])

    def cycles_df(self) -> pd.DataFrame:
        return pd.DataFrame(self.cycles, columns=["cycle_no", "end", "duration_s", "produced"])


# ------------------------------------------------------------------ проигрыватель
def advance(state: LiveShiftState, events: List[Event], idx: int, until: pd.Timestamp) -> int:
    """Подаёт в состояние все события, наступившие к моменту until, и делает проверки по времени."""
    while idx < len(events) and events[idx].ts <= until:
        state.apply(events[idx])
        idx += 1
    state.tick(until)
    return idx


class Replay:
    """Проигрывает смену в ускоренном времени. Время модели идёт от настенных часов × скорость."""

    def __init__(self, data: ShiftData, machine_id: str, shift_id: str, speed: float = 120.0,
                 mode: Optional[str] = None):
        self.data, self.machine_id, self.shift_id, self.mode = data, machine_id, shift_id, mode
        self.speed = float(speed)
        self.reset()

    def reset(self) -> None:
        self.events = build_events(self.data, self.machine_id, self.shift_id)
        self.state = LiveShiftState(self.machine_id, self.shift_id, self.mode)
        self.t0, self.t_end = self.events[0].ts, self.events[-1].ts
        self.total_s = (self.t_end - self.t0).total_seconds()
        self.sim_s = 0.0
        self.idx = 0
        self.running = False
        self._last_wall = time.time()
        self.idx = advance(self.state, self.events, 0, self.t0)      # shift_start

    @property
    def sim_ts(self) -> pd.Timestamp:
        return self.t0 + pd.Timedelta(seconds=self.sim_s)

    @property
    def done(self) -> bool:
        return self.state.finished

    def start(self) -> None:
        self._last_wall = time.time()
        self.running = not self.done

    def pause(self) -> None:
        self.tick()
        self.running = False

    def tick(self, wall_now: Optional[float] = None) -> int:
        """Двигает модельное время и подаёт новые события. Возвращает число поданных событий."""
        wall_now = time.time() if wall_now is None else wall_now
        if self.running:
            self.sim_s = min(self.sim_s + (wall_now - self._last_wall) * self.speed, self.total_s)
        self._last_wall = wall_now
        before = self.idx
        self.idx = advance(self.state, self.events, self.idx, self.sim_ts)
        if self.done:
            self.running = False
        return self.idx - before

    def jump_to(self, sim_s: float) -> None:
        """Мгновенно перематывает модельное время (для тестов и демонстрации)."""
        self.sim_s = min(max(sim_s, self.sim_s), self.total_s)
        self.idx = advance(self.state, self.events, self.idx, self.sim_ts)
