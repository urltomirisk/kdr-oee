"""Переключение языка интерфейса (русский / казахский).

Как это устроено. Весь код приложения написан на русском. Для казахского языка в словаре
(translations_kk.py) лежат пары «русская фраза → казахский перевод». Перед показом на экране
фразы заменяются на казахские: подписи, кнопки, таблицы, подписи на графиках. Что в словаре
не нашлось, остаётся по-русски, ничего не ломается. Внутренние значения (категории причин,
имена столбцов в коде, данные в файлах) не меняются: переводится только то, что видит человек.

Тексты ИИ-объяснений и сообщения станков намеренно остаются на русском.
Перевод выполнен через переводчик и может содержать неточности.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Callable, Dict

LANGS = {"ru": "Русский", "kk": "Қазақша"}
SESSION_KEY = "lang_code"
CYR = re.compile("[А-Яа-яЁё]")
LETTER = "A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі"


def _dictionary() -> Dict[str, str]:
    from translations_kk import KK
    return KK


@lru_cache(maxsize=1)
def _pattern():
    kk = _dictionary()
    keys = sorted((k for k in kk if k), key=len, reverse=True)
    parts = []
    for k in keys:
        p = re.escape(k)
        if re.match(f"[{LETTER}]", k[0]):
            p = f"(?<![{LETTER}])" + p
        if re.match(f"[{LETTER}]", k[-1]):
            p += f"(?![{LETTER}])"
        parts.append(p)
    return re.compile("|".join(parts)) if parts else None


def to_kk(text: str) -> str:
    """Русский текст → казахский (по фрагментам из словаря)."""
    if not isinstance(text, str) or not CYR.search(text):
        return text
    pat, kk = _pattern(), _dictionary()
    return pat.sub(lambda m: kk[m.group(0)], text) if pat else text


def missing(text: str) -> bool:
    """Остались ли в тексте непереведённые русские буквы (для проверки полноты словаря)."""
    pat = _pattern()
    rest = pat.sub("\x00", text) if pat else text
    return bool(CYR.search(rest))


def get_lang() -> str:
    try:
        import streamlit as st
        return st.session_state.get(SESSION_KEY, "ru")
    except Exception:  # noqa: BLE001
        return "ru"


def tr(text: Any) -> Any:
    """Перевод строки на выбранный язык. Не строки возвращает как есть."""
    if get_lang() == "kk" and isinstance(text, str):
        return to_kk(text)
    return text


# ------------------------------------------------------------------ перевод структур
def _walk(obj: Any) -> Any:
    if isinstance(obj, str):
        return to_kk(obj)
    if isinstance(obj, dict):
        return {k: _walk(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_walk(v) for v in obj) if isinstance(obj, list) else tuple(_walk(v) for v in obj)
    return obj


def translate_figure(fig):
    """Копия графика Plotly с переведёнными подписями, названиями рядов и категориями."""
    import plotly.graph_objects as go
    return go.Figure(_walk(fig.to_plotly_json()))


def translate_frame(df):
    """Копия таблицы для показа: переведены названия столбцов и текстовые ячейки."""
    import pandas as pd
    if not isinstance(df, pd.DataFrame):
        return df
    out = df.copy()
    out.columns = [to_kk(c) if isinstance(c, str) else c for c in out.columns]
    for col in out.columns:
        if out[col].dtype == object:
            out[col] = out[col].map(lambda v: to_kk(v) if isinstance(v, str) else v)
    if isinstance(out.index, pd.Index) and out.index.dtype == object:
        out.index = [to_kk(v) if isinstance(v, str) else v for v in out.index]
    return out


# ------------------------------------------------------------------ подмена функций Streamlit
_TEXT_KW = ("label", "body", "placeholder", "help", "text", "caption", "title", "message")
# (имя функции, номера позиционных аргументов-текстов)
_FUNCS = {
    "markdown": (0,), "caption": (0,), "write": (), "text": (0,), "header": (0,), "subheader": (0,), "title": (0,),
    "info": (0,), "warning": (0,), "error": (0,), "success": (0,), "toast": (0,), "spinner": (0,),
    "button": (0,), "download_button": (0,), "form_submit_button": (0,), "link_button": (0,),
    "text_input": (0,), "text_area": (0,), "number_input": (0,), "selectbox": (0,), "multiselect": (0,),
    "radio": (0,), "checkbox": (0,), "toggle": (0,), "date_input": (0,), "file_uploader": (0,),
    "slider": (0,), "expander": (0,), "popover": (0,), "chat_input": (0,), "metric": (0,),
    "segmented_control": (0,), "pills": (0,),
}
_WITH_OPTIONS = {"selectbox", "multiselect", "radio", "segmented_control", "pills"}
_installed = False


def _wrap(orig: Callable, name: str, offset: int) -> Callable:
    pos = _FUNCS[name]

    def wrapper(*args, **kwargs):
        if get_lang() != "kk":
            return orig(*args, **kwargs)
        args = list(args)
        for i in pos:
            j = i + offset
            if j < len(args) and isinstance(args[j], str):
                args[j] = to_kk(args[j])
        for k in _TEXT_KW:
            if isinstance(kwargs.get(k), str):
                kwargs[k] = to_kk(kwargs[k])
        if name in _WITH_OPTIONS:
            fmt = kwargs.get("format_func")
            kwargs["format_func"] = (lambda x, f=fmt: to_kk(str(f(x) if f else x)))
        return orig(*args, **kwargs)

    wrapper.__name__ = getattr(orig, "__name__", name)
    return wrapper


def install() -> None:
    """Подменяет функции вывода Streamlit один раз за время жизни процесса."""
    global _installed
    if _installed:
        return
    import streamlit as st
    from streamlit.delta_generator import DeltaGenerator

    for name in _FUNCS:
        if hasattr(st, name):
            setattr(st, name, _wrap(getattr(st, name), name, 0))
        if hasattr(DeltaGenerator, name):
            setattr(DeltaGenerator, name, _wrap(getattr(DeltaGenerator, name), name, 1))

    def _tabs(orig, offset):
        def f(*args, **kwargs):
            if get_lang() == "kk":
                args = list(args)
                if len(args) > offset:
                    args[offset] = [to_kk(x) if isinstance(x, str) else x for x in args[offset]]
            return orig(*args, **kwargs)
        return f

    def _frame(orig, offset):
        def f(*args, **kwargs):
            if get_lang() == "kk":
                args = list(args)
                if len(args) > offset:
                    args[offset] = translate_frame(args[offset])
                elif "data" in kwargs:
                    kwargs["data"] = translate_frame(kwargs["data"])
            return orig(*args, **kwargs)
        return f

    def _plot(orig, offset):
        def f(*args, **kwargs):
            if get_lang() == "kk":
                args = list(args)
                try:
                    if len(args) > offset:
                        args[offset] = translate_figure(args[offset])
                    elif "figure_or_data" in kwargs:
                        kwargs["figure_or_data"] = translate_figure(kwargs["figure_or_data"])
                except Exception:  # noqa: BLE001 — не мешаем показу, если график нестандартный
                    pass
            return orig(*args, **kwargs)
        return f

    for name, maker in (("tabs", _tabs), ("dataframe", _frame), ("table", _frame), ("plotly_chart", _plot)):
        if hasattr(st, name):
            setattr(st, name, maker(getattr(st, name), 0))
        if hasattr(DeltaGenerator, name):
            setattr(DeltaGenerator, name, maker(getattr(DeltaGenerator, name), 1))
    _installed = True
