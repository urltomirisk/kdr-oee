import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import i18n
from translations_kk import KK

ROOT = Path(__file__).resolve().parents[1]
CYR = re.compile("[А-Яа-яЁё]")
IGNORE = {"абвгдеёжзийклмнопрстуфхцчшщъыьэюя"}      # таблица транслитерации в store.slugify, не показывается


def test_basic_translation():
    assert i18n.to_kk("Доступность") == "Қолжетімділік"
    assert i18n.to_kk("Брак за смену") == "Ауысымдағы ақау"
    assert i18n.to_kk("Остановки смены") != "Остановки смены"
    # числа, латиница и неизвестные слова не ломаются
    assert i18n.to_kk("OEE 76,0 %") == "OEE 76,0 %"
    assert i18n.to_kk("Логин admin") == "Логин admin"


def test_word_boundaries():
    # короткий ключ «шт» не должен портить слова, где он встречается внутри
    assert i18n.to_kk("штамп") == "штамп"
    assert i18n.to_kk("432 шт") == "432 дана"


def test_categories_translated_but_stay_russian_internally():
    from config import CATEGORIES
    for c in CATEGORIES:
        assert c in KK, c
        assert KK[c] != c


def test_values_have_no_russian_only_letters():
    # казахский тоже кириллица, но букв ё и ъ в переводе быть не должно: так видно забытый русский текст
    for k, v in KK.items():
        assert not re.search("[ёъЁЪ]", v), (k, v)


def test_main_ui_strings_are_covered():
    """Все русские строки в интерфейсных модулях должны быть в словаре (кроме перечисленных исключений)."""
    skip_files = {"assistant.py", "ai_reasoning.py", "oee_calc.py", "summary.py", "data_loader.py", "ui.py"}
    files = [p for p in ROOT.glob("*.py") if p.name in {"app.py", "charts.py", "forecast.py", "schedule.py", "store.py", "fleet.py"}]
    missing = []
    for p in files:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and CYR.search(n.value) and id(n) not in docs:
                if n.value in IGNORE:
                    continue
                if i18n.missing(n.value):
                    missing.append((p.name, n.value[:60]))
    assert not missing, missing[:25]
