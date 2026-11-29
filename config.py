"""Общие настройки проекта «Разбор смены с ИИ» (KDR OEE)."""
from __future__ import annotations

from datetime import timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DECISIONS_DIR = BASE_DIR / "decisions"      # сюда сохраняются выборы мастера

# Время в данных всегда с явным смещением +05:00 (Казахстан).
LOCAL_TZ = timezone(timedelta(hours=5))

# Категории причин остановки (как в Гайде) + служебная «на уточнение».
CAT_BREAKDOWN = "поломка"
CAT_CHANGEOVER = "переналадка"
CAT_MATERIAL = "ожидание сырья"
CAT_OTHER = "иное"
CAT_CLARIFY = "на уточнение"

CATEGORIES = [CAT_BREAKDOWN, CAT_CHANGEOVER, CAT_MATERIAL, CAT_OTHER]
CATEGORIES_WITH_CLARIFY = CATEGORIES + [CAT_CLARIFY]

# --- пороги онлайн-мониторинга (можно менять под конкретный станок) ---
SLOW_FACTOR = 1.10          # цикл считается замедленным, если длиннее идеального более чем на 10 %
SLOW_MIN_CYCLES = 5         # серия замедления = не менее 5 подряд идущих циклов
LONG_STOP_MIN = 10          # остановка дольше 10 минут — повод напомнить о причине
FORECAST_MIN_ELAPSED_MIN = 45   # прогноз выпуска строим после 45 мин планового времени
HEARTBEAT_MIN_S = 90        # нет циклов дольше max(90 с, 3 идеальных цикла) в состоянии РАБОТА
HEARTBEAT_CYCLES = 3
RATE_WINDOW_S = 600         # окно для «темпа за последние 10 минут»

# Допуск при сверке с эталоном (в процентных пунктах).
CHECK_TOLERANCE_PCT = 1e-6

# Контрольная смена: OEE обязан быть ровно 76 %.
CONTROL_SHIFT_ID = "S01"
CONTROL_MACHINE_ID = "TPA-01"
CONTROL_OEE_PCT = 76.0
