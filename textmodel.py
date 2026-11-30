"""Обучаемый классификатор текста остановок: TF-IDF по символам + логистическая регрессия (scikit-learn).

Зачем он нужен. Правила в ai_reasoning.py знают заданный набор слов. Живые записи мастера бывают другими:
«подтекание гидравлики», «поставили другую оснастку», опечатки. Модель обучена на размеченных
примерах и узнаёт такие формулировки по похожести символьных кусочков слов.

Что и как. Каждая запись (сообщение станка или заметка мастера) классифицируется отдельно на 5 классов:
поломка, переналадка, ожидание сырья, иное и «нет причины» (служебный текст вроде «Цикл остановлен»).
Дальше записи сверяются так же, как в правилах: совпали — причина, разошлись — просим уточнить.

Обучение занимает около секунды и запускается само при первом обращении (результат кэшируется в
app_data/textmodel.joblib вместе с версией scikit-learn). Вручную: python textmodel.py
Выборка для обучения собирается кодом из шаблонов (build_corpus): настоящих размеченных записей слишком мало.
Честная проверка: data/ml/holdout.csv. Это фразы в другой формулировке, чем шаблоны, модель их при обучении не видит.
Метрики печатаются командой python textmodel.py и приведены в README.
"""
from __future__ import annotations

import logging
import random
import re
from pathlib import Path
from typing import List, Optional, Tuple

from config import (BASE_DIR, CAT_BREAKDOWN, CAT_CHANGEOVER, CAT_MATERIAL, CAT_OTHER)

log = logging.getLogger(__name__)

NO_CAUSE = "нет причины"
LABELS = [CAT_BREAKDOWN, CAT_CHANGEOVER, CAT_MATERIAL, CAT_OTHER, NO_CAUSE]
MODEL_PATH = BASE_DIR / "app_data" / "textmodel.joblib"
HOLDOUT_PATH = BASE_DIR / "data" / "ml" / "holdout.csv"
MIN_CONFIDENCE = 0.55            # ниже — модель считает, что причины в записи не видно

# ---------------------------------------------------------------- обучающие фразы (по классам)
_PARTS = {
    CAT_BREAKDOWN: [
        "падение давления в контуре", "давление в гидросистеме упало", "перегрев цилиндра", "перегрев зоны {n}",
        "аварийный останов: перегрев зоны {n}", "ошибка датчика {d}", "обрыв термопары зоны {n}",
        "течь гидравлического масла", "утечка масла из гидроцилиндра", "отказ гидронасоса", "сбой привода шнека",
        "неисправность нагревателя", "заклинило выталкиватель", "короткое замыкание в цепи нагрева",
        "поломка замка смыкания", "не держит давление впрыска", "сработала защита двигателя", "сгорел нагреватель",
        "посторонний шум в приводе", "авария: отказ датчика положения", "температура выше допустимой",
        "поломка шнека", "лопнул шланг высокого давления", "сбой контроллера, ошибка {n}0",
        "меняли термопару, прогрели цилиндр", "заменили нагреватель на зоне {n}", "заменили датчик {d}",
        "устранили течь, после проверки запустились", "отремонтировали насос", "починили привод",
        "вызывали слесаря, устраняли неисправность", "ремонт гидравлики", "заменили уплотнения цилиндра",
        "поменяли предохранитель, станок запустили", "прочистили сопло, заменили термопару",
        "нашли течь масла, подтянули фитинг", "станок ломался, ждали ремонтников",
    ],
    CAT_CHANGEOVER: [
        "переналадка на другое изделие", "запрос на смену формы", "смена формы", "установка новой оснастки",
        "оснастка снята, идёт наладка", "режим наладки", "наладка станка под новый артикул",
        "переход на изделие «{p}»", "смена изделия: {p}", "подготовка к выпуску другого изделия",
        "менял форму на {p}", "поставили другую форму, настроили режимы", "переналадка, делали пробные отливки",
        "делали пробные детали, подбирали режим", "перенастроили станок под {p}", "смена оснастки и цвета",
        "настройка параметров под новую форму", "ждали наладчика, меняли оснастку", "сменили цвет материала, промывка",
        "наладка после установки формы", "подгоняли параметры под новый артикул", "заменили форму по плану",
    ],
    CAT_MATERIAL: [
        "нижний уровень в бункере", "бункер пуст", "нет материала в загрузчике", "низкий уровень сырья",
        "нет гранулы в бункере", "ожидание сырья", "недостаточно гранулята", "датчик уровня: материала нет",
        "гранулу подвезли только к концу остановки", "ждали сырьё со склада", "привезли мешки с гранулой, засыпали",
        "не было полиэтилена, ждали поставку", "ждали подвоз материала", "сырьё закончилось, ждали погрузчик",
        "засыпали гранулу, как привезли", "ждали биг-бэг с материалом", "нет сырья на линии, ждали",
        "материал не подвезли вовремя", "гранулу долго не привозили", "сушили материал, ждали подвоз",
    ],
    CAT_OTHER: [
        "обед", "перерыв на обед", "уборка рабочего места", "уборка станка и площадки", "совещание, оператор отошёл",
        "оператор отошёл", "нет оператора на станке", "инструктаж по технике безопасности", "перекур",
        "отключили электричество", "отключение электроэнергии на участке", "остановка по команде оператора",
        "нажата кнопка стоп оператором", "плановое обслуживание по графику", "ждали указаний начальника",
        "проверка качества отделом контроля", "простой по организационным причинам", "передача смены",
        "ждали упаковку", "ждали тару для готовых изделий", "внеплановая проверка комиссией",
    ],
    NO_CAUSE: [
        "цикл остановлен", "остановка", "стоп", "машина остановлена", "простой", "станок остановлен",
        "останов", "причину не зафиксировали", "при передаче смены причину не записали", "не знаю причину",
        "причина неясна", "без пояснений", "не записали", "причина не установлена", "не выяснили, почему встали",
        "ничего не записано", "остановка без причины", "причина неизвестна", "не помню, что было",
    ],
}
_FILLERS = ["", "", "", " после проверки запустились", " около 10 минут", " по заявке мастера", " на втором станке",
            " в начале смены", " ночью", " ждали", ", станок запустили", ". Запустились"]
_PRODUCTS = ["корпус", "крышка", "стакан", "ведро", "тазик", "контейнер", "вёдра 10 л"]
_DATA = ["давления", "температуры", "положения", "уровня масла", "скорости"]


def _typo(s: str, rnd: random.Random) -> str:
    """Опечатка: пропуск или двойная буква (мастер печатает быстро)."""
    if len(s) < 6:
        return s
    i = rnd.randrange(1, len(s) - 1)
    return s[:i] + s[i + 1:] if rnd.random() < 0.5 else s[:i] + s[i] + s[i:]


def build_corpus(seed: int = 7) -> Tuple[List[str], List[str]]:
    """Размеченная выборка из шаблонов: подстановки, вариации регистра, добавки, опечатки."""
    rnd = random.Random(seed)
    texts: List[str] = []
    labels: List[str] = []
    for label, parts in _PARTS.items():
        for part in parts:
            for _ in range(14):
                s = part.format(n=rnd.randint(1, 4), d=rnd.choice(_DATA), p=rnd.choice(_PRODUCTS))
                s += rnd.choice(_FILLERS) if label != NO_CAUSE else ""
                r = rnd.random()
                if r < 0.15:
                    s = s.capitalize()
                elif r < 0.25:
                    s = s.upper()
                if rnd.random() < 0.25:
                    s = _typo(s, rnd)
                texts.append(s.strip())
                labels.append(label)
    return texts, labels


# ---------------------------------------------------------------- обучение и сохранение
def _make_pipeline():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    return make_pipeline(
        TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), lowercase=True, sublinear_tf=True, min_df=1),
        LogisticRegression(C=12.0, max_iter=2000))


def train(save: bool = True):
    """Обучает модель на выборке из build_corpus и (по умолчанию) сохраняет её."""
    import joblib
    import sklearn
    texts, labels = build_corpus()
    model = _make_pipeline().fit(texts, labels)
    if save:
        try:
            MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
            joblib.dump({"model": model, "sklearn": sklearn.__version__, "labels": list(model.classes_)}, MODEL_PATH)
        except OSError as exc:      # нет прав на запись — не страшно, модель живёт в памяти
            log.warning("Не удалось сохранить модель (%s).", exc)
    return model


_MODEL = None


def get_model():
    """Загружает сохранённую модель; если её нет или версия scikit-learn другая — обучает заново (≈1 с)."""
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    try:
        import joblib
        import sklearn
        if MODEL_PATH.exists():
            blob = joblib.load(MODEL_PATH)
            if blob.get("sklearn") == sklearn.__version__:
                _MODEL = blob["model"]
                return _MODEL
    except Exception as exc:  # noqa: BLE001 — повреждённый файл, другая версия
        log.warning("Сохранённая модель не подошла (%s) — обучаем заново.", exc)
    _MODEL = train()
    return _MODEL


def available() -> bool:
    try:
        import sklearn  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def predict(text: str) -> Optional[Tuple[str, float]]:
    """(класс, уверенность) для одной записи. None — текста нет, scikit-learn недоступен или модель не уверена."""
    text = (text or "").strip()
    if not text or not available():
        return None
    try:
        model = get_model()
        proba = model.predict_proba([text])[0]
    except Exception as exc:  # noqa: BLE001
        log.warning("Классификатор текста недоступен: %s", exc)
        return None
    i = int(proba.argmax())
    label, conf = str(model.classes_[i]), float(proba[i])
    if conf < MIN_CONFIDENCE:
        return None
    return label, conf


# ---------------------------------------------------------------- проверка качества
def evaluate_holdout() -> dict:
    """Точность на фразах из data/ml/holdout.csv (колонки text, label), которых модель не видела."""
    import pandas as pd
    df = pd.read_csv(HOLDOUT_PATH, encoding="utf-8-sig")
    model = get_model()
    pred = model.predict(df["text"].tolist())
    ok = [p == t for p, t in zip(pred, df["label"])]
    wrong = [(t, tl, p) for t, tl, p, o in zip(df["text"], df["label"], pred, ok) if not o]
    return {"n": len(df), "accuracy": sum(ok) / len(df), "wrong": wrong}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    train()
    rep = evaluate_holdout()
    print(f"Обучено. Проверка на {rep['n']} новых фразах: точность {rep['accuracy']:.1%}")
    for t, true, got in rep["wrong"]:
        print(f"  ошибка: «{t}»: верно «{true}», модель «{got}»")
