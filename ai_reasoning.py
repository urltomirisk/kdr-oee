"""ИИ-модуль: вероятная причина остановки по сообщению станка и заметке мастера.

Контракт ответа (строго JSON из трёх ключей):
    {"category": "поломка | переналадка | ожидание сырья | иное",
     "explanation": "краткое объяснение",
     "conflict": true | false}

Режимы (AI_MODE в .env):
    mock    — только правила и словари, без интернета и ключа;
    ml      — правила + обученный классификатор текста (textmodel.py): модель подключается там, где правила
              не нашли причину (другие формулировки, опечатки); работает локально, без ключа;
    openai  — языковая модель (OpenAI или совместимая: Ollama, vLLM...);
    auto    — openai, если есть OPENAI_API_KEY, иначе ml (если установлен scikit-learn), иначе mock.
Любая ошибка облака → автоматический откат на ml/mock. Ключ хранится только в .env.

В интерфейсе остановка с conflict=true показывается как «на уточнение»:
мастера просят выбрать причину самому (см. effective_category).
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from config import (BASE_DIR, CAT_BREAKDOWN, CAT_CHANGEOVER, CAT_CLARIFY,
                    CAT_MATERIAL, CAT_OTHER, CATEGORIES)

log = logging.getLogger(__name__)

try:  # .env необязателен
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except Exception:  # noqa: BLE001
    pass

# ------------------------------------------------------------------ правила (mock)
# (регулярка, человекочитаемый признак). Корни слов, регистр не важен.
RULES: Dict[str, List[Tuple[str, str]]] = {
    CAT_BREAKDOWN: [
        (r"давлен", "падение давления"), (r"\bтечь|течи|утечк|протеч|подтек", "течь"),
        (r"перегрев|температур", "перегрев"), (r"поломк|авари|неисправ|отказ|сломал", "неисправность"),
        (r"заклин|обрыв|замыкан|короткое", "заклинивание/обрыв"),
        (r"ошибк|датчик|сбой", "ошибка оборудования"), (r"насос|гидравл|привод|нагреват|термопар", "узел станка"),
        (r"ремонт|починил|устранил|устранен", "ремонт"),
    ],
    CAT_CHANGEOVER: [
        (r"наладк|переналад|настройк", "наладка"), (r"оснастк", "оснастка"),
        (r"\bформ[аыуе]\b|формы|форму", "смена формы"), (r"пробн", "пробная деталь"),
        (r"смена (изделия|артикула|продукта)|другое изделие", "смена изделия"),
    ],
    CAT_MATERIAL: [
        (r"гранул", "гранулят"), (r"сырь|материал", "сырьё"), (r"бункер", "бункер"),
        (r"биг-?бэг|мешк|паллет", "подвоз сырья"), (r"подвез|привез|подвоз|поставк", "подвоз"),
        (r"нижний уровень|нет (сырья|материала)|закончил(ось|ся) (сырь|гранул)", "нехватка сырья"),
    ],
    CAT_OTHER: [
        (r"уборк|обед|перекур|совещан|инструктаж|нет оператора|оператор (отсутств|отошел|отошла)|"
         r"электричеств|отключение (света|электро)|простой по организац", "организационная причина"),
    ],
}
_COMPILED = {c: [(re.compile(p, re.I), label) for p, label in rules] for c, rules in RULES.items()}

# Запись явно говорит «причина не известна» — это не причина, а отсутствие информации.
_UNKNOWN_RE = re.compile(
    r"не (зафиксирова|указан|извест|выясн|установ|записан|поня)|причин[аы] (не|неясн|неизвестн)|"
    r"не знаю|без причин|неясно", re.I)
# Служебные сообщения контроллера без причины.
_GENERIC_MSG_RE = re.compile(r"^(цикл остановлен|остановка|стоп|останов|машина остановлена)\.?$", re.I)


def _score(text: str) -> Tuple[Dict[str, int], Dict[str, List[str]]]:
    scores: Dict[str, int] = {c: 0 for c in CATEGORIES}
    why: Dict[str, List[str]] = {c: [] for c in CATEGORIES}
    for cat, rules in _COMPILED.items():
        for rx, label in rules:
            if rx.search(text):
                scores[cat] += 1
                if label not in why[cat]:
                    why[cat].append(label)
    return scores, why


def _guess(text: str) -> Tuple[Optional[str], List[str]]:
    """(категория | None, признаки). None — текст пустой/служебный/без причины."""
    text = (text or "").strip()
    if not text or _GENERIC_MSG_RE.match(text):
        return None, []
    scores, why = _score(text)
    best = max(scores.values())
    if best == 0:
        return None, []
    top = [c for c, s in scores.items() if s == best]
    # при ничьей между категориями приоритет у более «конкретной» причины
    for cat in (CAT_CHANGEOVER, CAT_MATERIAL, CAT_BREAKDOWN, CAT_OTHER):
        if cat in top:
            return cat, why[cat]
    return None, []


def _guess_text(text: str, use_ml: bool) -> Tuple[Optional[str], List[str]]:
    """Сначала правила; если они причины не нашли и включён ml, спрашиваем обученный классификатор текста."""
    cat, why = _guess(text)
    if cat or not use_ml:
        return cat, why
    text = (text or "").strip()
    if not text or _GENERIC_MSG_RE.match(text) or _UNKNOWN_RE.search(text):
        return None, []
    import textmodel
    pred = textmodel.predict(text)
    if pred and pred[0] in CATEGORIES:
        return pred[0], [f"классификатор текста, уверенность {pred[1]:.0%}"]
    return None, []


@dataclass
class AIResult:
    category: str
    explanation: str
    conflict: bool
    engine: str = "mock"          # mock | ml | openai | mock (откат)

    def to_json(self) -> str:
        return json.dumps({"category": self.category, "explanation": self.explanation,
                           "conflict": self.conflict}, ensure_ascii=False)


def classify_mock(message: str, note: str, use_ml: bool = False) -> AIResult:
    """Правила (и при use_ml обученный классификатор там, где правила молчат): сначала смотрим каждую запись
    отдельно, потом сверяем."""
    res = _reconcile(message, note, use_ml)
    if use_ml and "классификатор текста" in res.explanation:
        res.engine = "ml"
    return res


def _reconcile(message: str, note: str, use_ml: bool) -> AIResult:
    msg, note = (message or "").strip(), (note or "").strip()
    cm, why_m = _guess_text(msg, use_ml)
    cn, why_n = (None, []) if _UNKNOWN_RE.search(note) else _guess_text(note, use_ml)
    note_says_unknown = bool(note) and bool(_UNKNOWN_RE.search(note))

    def quote(label: str, text: str) -> str:
        return f"{label}: «{text}»" if text else f"{label}: записи нет"

    if cm and cn and cm != cn:
        return AIResult(
            CAT_OTHER,
            f"Записи противоречат друг другу. {quote('Станок', msg)} похоже на «{cm}» ({', '.join(why_m)}), "
            f"а {quote('мастер', note)} — на «{cn}» ({', '.join(why_n)}). Уточните причину.",
            True)
    if cm and cn:
        return AIResult(
            cm, f"Обе записи указывают на «{cm}». {quote('Станок', msg)} ({', '.join(why_m)}); "
                f"{quote('мастер', note)} ({', '.join(why_n)}).", False)
    if cn:
        return AIResult(
            cn, f"Причину называет заметка мастера: {quote('мастер', note)} ({', '.join(why_n)}). "
                f"Сообщение станка причины не содержит: {quote('станок', msg)}.", False)
    if cm:
        return AIResult(
            cm, f"Причину показывает сообщение станка: {quote('станок', msg)} ({', '.join(why_m)}). "
                f"Заметки мастера {'нет' if not note else 'не уточняют причину'}.", False)
    tail = " Мастер прямо отметил, что причина не зафиксирована." if note_says_unknown else ""
    return AIResult(
        CAT_OTHER,
        f"Причину определить нельзя: {quote('станок', msg)}; {quote('мастер', note)}.{tail} Укажите причину вручную.",
        True)


# ------------------------------------------------------------------ языковая модель
SYSTEM_PROMPT = f"""Ты помощник мастера смены на заводе пластиковых изделий (термопластавтоматы).
По сообщению контроллера станка и заметке мастера определи вероятную причину остановки.
Категории (ровно одна): "{CAT_BREAKDOWN}", "{CAT_CHANGEOVER}", "{CAT_MATERIAL}", "{CAT_OTHER}".
Правила:
- Опирайся только на тексты ниже, ничего не выдумывай.
- Если обе записи указывают на одну причину — conflict=false.
- Если записи указывают на РАЗНЫЕ причины — conflict=true, в explanation назови обе и попроси уточнить.
- Если причина не названа ни в одной записи (служебное «Цикл остановлен», «причину не зафиксировали») —
  conflict=true, category="{CAT_OTHER}", попроси уточнить.
- Если одна запись пустая, а другая даёт причину — conflict=false.
- explanation: 1–2 коротких предложения по-русски, упомяни и сообщение станка, и заметку мастера.
Верни СТРОГО JSON без текста вокруг: {{"category": "...", "explanation": "...", "conflict": true|false}}

Примеры:
Станок: «Зафиксировано падение давления в контуре». Мастер: «Устранили течь, после проверки запустились.»
-> {{"category": "{CAT_BREAKDOWN}", "explanation": "Падение давления и устранённая течь — неисправность узла станка.", "conflict": false}}
Станок: «Перегрев цилиндра». Мастер: «Ждали гранулу, привезли позже.»
-> {{"category": "{CAT_OTHER}", "explanation": "Станок сообщает о перегреве (поломка), мастер — об ожидании сырья. Уточните причину.", "conflict": true}}
Станок: «Цикл остановлен». Мастер: «При передаче смены причину не зафиксировали.»
-> {{"category": "{CAT_OTHER}", "explanation": "Ни станок, ни мастер не называют причину. Уточните причину.", "conflict": true}}"""


def _parse_llm_json(raw: str) -> AIResult:
    m = re.search(r"\{.*\}", raw, re.S)
    obj = json.loads(m.group(0) if m else raw)
    cat = str(obj["category"]).strip().lower()
    if cat not in CATEGORIES:
        raise ValueError(f"недопустимая категория: {cat!r}")
    expl = str(obj["explanation"]).strip()
    if not expl:
        raise ValueError("пустое объяснение")
    conflict = obj["conflict"]
    if isinstance(conflict, str):
        conflict = conflict.strip().lower() in ("true", "да", "1")
    return AIResult(cat, expl, bool(conflict), engine="openai")


def classify_llm(message: str, note: str) -> AIResult:
    from openai import OpenAI  # импорт здесь: пакет нужен только в облачном режиме
    kwargs = {"api_key": os.getenv("OPENAI_API_KEY")}
    if os.getenv("OPENAI_BASE_URL"):
        kwargs["base_url"] = os.getenv("OPENAI_BASE_URL")
    client = OpenAI(**kwargs)
    resp = client.chat.completions.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        temperature=0,
        timeout=20,
        response_format={"type": "json_object"},
        messages=[{"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": f"Станок: «{message}»\nМастер: «{note}»"}],
    )
    return _parse_llm_json(resp.choices[0].message.content or "")


def _ml_ready() -> bool:
    try:
        import textmodel
        return textmodel.available()
    except Exception:  # noqa: BLE001
        return False


def current_mode() -> str:
    mode = os.getenv("AI_MODE", "auto").strip().lower()
    if mode == "auto":
        if os.getenv("OPENAI_API_KEY"):
            return "openai"
        return "ml" if _ml_ready() else "mock"
    if mode == "ml" and not _ml_ready():
        return "mock"
    return mode if mode in ("mock", "ml", "openai") else "mock"


@lru_cache(maxsize=512)
def _classify_cached(message: str, note: str, mode: str) -> AIResult:
    if not (message or "").strip() and not (note or "").strip():
        return classify_mock(message, note)       # данных нет — модель не нужна
    if mode == "openai":
        try:
            llm = classify_llm(message, note)
            rules = classify_mock(message, note, use_ml=_ml_ready())
            # страховка: правила увидели противоречие, а модель нет — доверяем осторожности
            if rules.conflict and not llm.conflict:
                return AIResult(llm.category, llm.explanation + " (Правила проверки видят возможное противоречие — "
                                "лучше подтвердить причину.)", True, "openai")
            return llm
        except Exception as exc:  # noqa: BLE001 — сеть, ключ, лимиты, плохой JSON
            log.warning("Облачная модель недоступна (%s) — используем правила.", exc)
            res = classify_mock(message, note, use_ml=_ml_ready())
            res.engine = "mock (откат)"
            return res
    return classify_mock(message, note, use_ml=(mode == "ml" and _ml_ready()))


def classify(message: str, note: str, mode: Optional[str] = None) -> AIResult:
    """Главная функция модуля. mode=None — берётся из окружения."""
    return _classify_cached((message or "").strip(), (note or "").strip(), mode or current_mode())


def effective_category(result: AIResult) -> str:
    """Что показываем мастеру: при противоречии/нехватке данных — «на уточнение»."""
    return CAT_CLARIFY if result.conflict else result.category
