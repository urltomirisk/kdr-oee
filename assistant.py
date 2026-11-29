"""Помощник по смене: отвечает на вопросы простым языком по цифрам этой смены.

Без ключа работает на правилах: распознаёт тему вопроса и собирает ответ из расчётов (ничего не выдумывает).
С ключом (OPENAI_API_KEY) вопрос и те же факты отправляются языковой модели, а при ошибке ответ даёт правило.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

import pandas as pd

from ai_reasoning import current_mode
from forecast import Assumptions, Rec, fmt_money, money_table
from oee_calc import OEEResult
from timefmt import fmt_span
from summary import fmt_int, fmt_min, fmt_pct, pieces_losses, verdict

log = logging.getLogger(__name__)

SUGGESTIONS = [
    "Почему не выполнен план?",
    "Какая главная причина простоев?",
    "Сколько потеряли на браке?",
    "Что улучшить в первую очередь?",
    "Сколько это стоит за год?",
    "Как посчитан OEE?",
]


@dataclass
class Facts:
    res: OEEResult
    reasons: pd.DataFrame            # category, minutes
    stops: pd.DataFrame              # resolved: start, end, minutes, category, status, kind, ...
    series: Optional[pd.DataFrame]
    recs: List[Rec]
    assumptions: Assumptions


def facts_json(f: Facts) -> str:
    """Короткая сводка для языковой модели (только числа смены)."""
    r = f.res
    stops = f.stops[f.stops["kind"] == "STOP"] if len(f.stops) else f.stops
    return json.dumps({
        "смена": r.shift_id, "станок": r.machine_id, "изделие": r.product,
        "план_годных": r.target_good, "годных": r.good, "недовыпуск": r.shortfall,
        "выпущено": r.produced, "брак": r.rejected,
        "OEE": r.oee, "доступность": r.availability, "производительность": r.performance, "качество": r.quality,
        "плановое_время_мин": r.planned_min, "работал_мин": r.run_min, "простой_мин": r.stop_min,
        "простои_по_причинам_мин": {x.category: round(float(x.minutes), 1) for x in f.reasons.itertuples() if x.minutes > 0},
        "остановки": [{"с": f"{x.start:%d.%m.%Y %H:%M}", "до": f"{x.end:%d.%m.%Y %H:%M}", "мин": round(float(x.minutes)),
                       "причина": x.category} for x in stops.itertuples()],
        "серий_замедления": 0 if f.series is None else len(f.series),
        "рекомендации": [x.title for x in f.recs],
    }, ensure_ascii=False)


def _has(q: str, *stems: str) -> bool:
    return any(s in q for s in stems)


def answer_rules(question: str, f: Facts) -> str:
    q = (question or "").lower().replace("ё", "е")
    r = f.res
    loss = pieces_losses(r)
    stops = f.stops[f.stops["kind"] == "STOP"] if len(f.stops) else f.stops
    stop_min = float(f.reasons["minutes"].sum()) if len(f.reasons) else 0.0

    if not q.strip():
        return "Задайте вопрос о смене или выберите подсказку ниже."
    if _has(q, "как посчит", "как считает", "формул", "что такое oee", "что такое оее"):
        return ("OEE = Доступность × Производительность × Качество. Доступность — доля планового времени, когда станок "
                "работал. Производительность — какую долю идеального темпа он выдавал за это время. Качество — доля "
                f"годных среди выпущенных. Здесь: {fmt_pct(r.availability)} × {fmt_pct(r.performance)} × "
                f"{fmt_pct(r.quality)} = {fmt_pct(r.oee)}. Подробный разбор — на вкладке «Расчёт OEE».")
    if _has(q, "привет", "здравств", "что умеешь", "помощь", "помоги"):
        return ("Я отвечаю по цифрам этой смены: выполнение плана, простои и их причины, брак, замедление, потери в "
                "деньгах и что улучшить. Выберите подсказку или задайте свой вопрос.")
    if _has(q, "улучш", "рекоменд", "совет", "что делать", "что сделать", "в первую очередь"):
        if not f.recs:
            return "По этой смене явных потерь нет, рекомендаций не нужно."
        return "Что сделать в первую очередь:\n" + "\n".join(f"{i}. **{x.title}.** {x.text}" for i, x in enumerate(f.recs[:3], 1))
    if _has(q, "стоит", "убыт", "денег", "деньги", "в деньг", "за год", "в год", "за месяц", "в месяц", "за недел", "в недел", "тенге"):
        t = money_table(r, f.assumptions)
        if t is None:
            return "Связь со станком пропадала, поэтому потери в деньгах посчитать нельзя."
        tot = t[t["Источник"] == "Всего"].iloc[0]
        return (f"Если каждая смена будет такой же, потери относительно идеальной работы составят около "
                f"{fmt_money(tot['Неделя'])} в неделю, {fmt_money(tot['Месяц'])} в месяц и {fmt_money(tot['Год'])} в год "
                f"(изделие — {fmt_int(f.assumptions.unit_cost)} тг, смен в сутки: {f.assumptions.shifts_per_day:g}). "
                "Цену изделия можно поменять на вкладке «Прогноз».")
    if _has(q, "брак", "дефект"):
        if not r.produced:
            return "Данных о выпуске нет."
        return (f"Брак — {fmt_int(r.rejected)} шт из {fmt_int(r.produced)} выпущенных ({fmt_pct(r.rejected / r.produced)}). "
                "Причину брака по данным определить нельзя: есть только итоговая сводка ОТК без привязки к циклам.")
    if _has(q, "замедл", "скорост", "медленн", "темп"):
        if f.series is None or not len(f.series):
            return "Замедленных серий циклов в этой смене не найдено."
        return (f"Найдено серий замедления: {len(f.series)}, вместе они отняли {fmt_min(float(f.series['lost_min'].sum()))} "
                f"рабочего времени. Это потеря производительности ({fmt_pct(r.performance)}). Таблица серий — на вкладке «Смена».")
    if _has(q, "главн", "причин", "почему стоял", "простои", "простой", "остановк", "стоял"):
        if stop_min <= 0:
            return "Остановок в плановое время не было."
        top = f.reasons.sort_values("minutes", ascending=False).iloc[0]
        parts = "; ".join(f"{x.category} — {fmt_min(x.minutes)}" for x in f.reasons.itertuples() if x.minutes > 0)
        longest = ""
        if len(stops):
            lg = stops.sort_values("minutes", ascending=False).iloc[0]
            longest = f" Самая длинная остановка: {fmt_span(lg['start'], lg['end'])}, {fmt_min(lg['minutes'])} ({lg['category']})."
        return (f"Станок стоял {fmt_min(stop_min)}. Главная причина — «{top['category']}»: {fmt_min(top['minutes'])} "
                f"({fmt_pct(top['minutes'] / stop_min, 0)}). По причинам: {parts}.{longest}")
    if _has(q, "план", "недовыпуск", "не хватило", "выполн"):
        text = verdict(r)
        if loss:
            text += (f" В штуках относительно идеала: остановки {fmt_int(loss['stops'])}, замедление "
                     f"{fmt_int(loss['speed'])}, брак {fmt_int(loss['quality'])}.")
        return text
    if _has(q, "oee", "оее", "эффективн"):
        if r.oee is None:
            return "OEE не рассчитан: связь со станком пропадала."
        parts = {"доступность": r.availability, "производительность": r.performance, "качество": r.quality}
        weak = min(parts, key=parts.get)
        return (f"OEE смены — {fmt_pct(r.oee)}: доступность {fmt_pct(r.availability)}, производительность "
                f"{fmt_pct(r.performance)}, качество {fmt_pct(r.quality)}. Слабее всего показатель «{weak}».")
    if _has(q, "доступн", "работал", "простаивал"):
        return f"Станок работал {fmt_min(r.run_min)} из {fmt_min(r.planned_min)} планового времени: доступность {fmt_pct(r.availability)}."
    if _has(q, "производительн"):
        return f"Производительность {fmt_pct(r.performance)}: столько от идеального темпа станок выдавал, пока работал."
    if _has(q, "качеств"):
        return f"Качество {fmt_pct(r.quality)}: годных {fmt_int(r.good)} из {fmt_int(r.produced)} выпущенных."
    return ("Такой вопрос я пока не разобрал. Могу ответить про выполнение плана, остановки и их причины, брак, "
            "замедление, OEE, потери в деньгах и что улучшить. Выберите подсказку или переформулируйте.")


def answer(question: str, f: Facts, use_llm: Optional[bool] = None) -> tuple[str, str]:
    """Возвращает (ответ, источник): 'rules' или 'llm'. Модель включается при наличии ключа."""
    base = answer_rules(question, f)
    if use_llm is None:
        use_llm = current_mode() == "openai"
    if not use_llm or not (question or "").strip():
        return base, "rules"
    try:
        from openai import OpenAI
        kwargs = {"api_key": os.getenv("OPENAI_API_KEY")}
        if os.getenv("OPENAI_BASE_URL"):
            kwargs["base_url"] = os.getenv("OPENAI_BASE_URL")
        resp = OpenAI(**kwargs).chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=0.2, timeout=25,
            messages=[
                {"role": "system", "content": "Ты помощник мастера на заводе пластиковых изделий. Отвечай по-русски, "
                 "коротко и простыми словами, ТОЛЬКО по данным смены ниже. Если данных нет — так и скажи. Не придумывай "
                 "числа и причины брака (в данных их нет). Если вопрос не про смену — вежливо верни к смене.\n"
                 "Данные: " + facts_json(f)},
                {"role": "user", "content": question}])
        text = (resp.choices[0].message.content or "").strip()
        return (text, "llm") if text else (base, "rules")
    except Exception as exc:  # noqa: BLE001 — сеть, ключ, лимиты
        log.warning("Помощник: модель недоступна (%s), отвечаем по правилам.", exc)
        return base, "rules"
