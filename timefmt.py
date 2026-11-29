"""Единый вид даты и времени: везде вместе «дата + время», чтобы смены разных дней не путались."""
from __future__ import annotations


def fmt_dt(t, seconds: bool = False) -> str:
    """06.11.2026 09:40 (или с секундами)."""
    return f"{t:%d.%m.%Y %H:%M:%S}" if seconds else f"{t:%d.%m.%Y %H:%M}"


def fmt_span(start, end=None) -> str:
    """Интервал: «06.11 09:40–10:10»; через полночь: «06.11 23:50 – 07.11 00:10»; идущий: «06.11 09:40–идёт»."""
    if end is None:
        return f"{start:%d.%m} {start:%H:%M}–идёт"
    if start.date() == end.date():
        return f"{start:%d.%m} {start:%H:%M}–{end:%H:%M}"
    return f"{start:%d.%m %H:%M} – {end:%d.%m %H:%M}"
