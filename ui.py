"""Оформление интерфейса: единый стиль карточек, светлая и тёмная тема, адаптивная вёрстка.

Принципы: все блоки выглядят одинаково (плоская карточка с тонкой рамкой), цвет только в маленьких
значках и отметках отклонений, главное читается за 3 секунды, цвет всегда дублируется текстом.
Тему выбирает пользователь в меню Streamlit (Settings → Theme) или она берётся из системы.
"""
from __future__ import annotations

import html
from typing import Optional

import streamlit as st

TOKENS = {
    "light": dict(page="#ffffff", card="#fafbfc", line="#e6e9ef", text="#1b2230", muted="#6b7385",
                  track="#e9ecf2", fill="#5b6b85", accent="#2f6fdb",
                  bad="#d64545", warn="#d9922b", good="#2e9d6a", info="#5b6b85",
                  bad_bg="#fdecec", warn_bg="#fdf3e3", good_bg="#e7f5ee", info_bg="#eceff5"),
    "dark": dict(page="#0f1218", card="#151a22", line="#242b36", text="#e8ecf3", muted="#8f9aae",
                 track="#242b36", fill="#8794ad", accent="#6ea1f5",
                 bad="#ef6b6b", warn="#f0b04f", good="#4cc08b", info="#8f9aae",
                 bad_bg="#2c1b1f", warn_bg="#2b2417", good_bg="#16281f", info_bg="#1d2430"),
}

# Значки в духе Lucide (контурные, 24x24).
_ICONS = {
    "clock": '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    "activity": '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    "gauge": '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
    "package": ('<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/>'
                '<path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'),
    "alert": ('<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
              '<path d="M12 9v4"/><path d="M12 17h.01"/>'),
    "check": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "down": '<polyline points="22 17 13.5 8.5 8.5 13.5 2 7"/><polyline points="16 17 22 17 22 11"/>',
    "target": '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
    "x": '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "wrench": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
    "layers": '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    "coins": '<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/><path d="m16.71 13.88.7.71-2.82 2.82"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "calendar": '<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "message": '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
}


def icon_svg(name: str, size: int = 18) -> str:
    body = _ICONS.get(name, _ICONS["info"])
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
            f'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')


def theme_type() -> str:
    """'light' или 'dark' — текущая тема приложения (запасной вариант — светлая)."""
    try:
        t = st.context.theme.type
        return t if t in ("light", "dark") else "light"
    except Exception:  # noqa: BLE001 — старые версии Streamlit
        return "light"


def build_css(theme: str = "light") -> str:
    """Стили не зависят от определения темы: фон и рамки полупрозрачные, текст наследуется от темы Streamlit.
    Поэтому блоки одинаково читаются и в светлой, и в тёмной теме сразу после переключения."""
    return """
<style>
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap');
:root{--kd-card:rgba(128,128,128,.07);--kd-line:rgba(128,128,128,.28);--kd-track:rgba(128,128,128,.25);
      --kd-fill:#7b8aa3;--kd-accent:#3f7fe6;--kd-bad:#e5484d;--kd-warn:#e0902a;--kd-good:#2fa36b;--kd-info:#7b8799;}
html,body,.stApp,.stApp p,.stApp label,.stApp button,.stApp input,.stApp textarea,.stApp li,
.stApp h1,.stApp h2,.stApp h3,.stApp h4,.stApp [data-baseweb]{font-family:'Manrope','Segoe UI',Arial,sans-serif}
.stApp span[data-testid="stIconMaterial"]{font-family:'Material Symbols Rounded' !important}
.block-container{padding:4.6rem 1.6rem 3rem;max-width:1240px}
[data-testid="stSidebar"],[data-testid="stSidebarCollapsedControl"],[data-testid="stAppDeployButton"],
.stAppDeployButton{display:none !important}
h1{letter-spacing:-0.02em;margin-bottom:0;font-size:1.9rem;font-weight:800}
h2,h3{letter-spacing:-0.01em;font-weight:700}

.st-key-topbar [data-testid="stHorizontalBlock"]{flex-wrap:nowrap;align-items:center}
.st-key-topbar [data-testid="stColumn"]{min-width:0}
.st-key-topbar [data-testid="stColumn"]:last-child{flex:0 0 auto;width:auto}
.brand{display:flex;align-items:center;gap:12px}
.brand .logo{width:38px;height:38px;border-radius:11px;background:var(--kd-accent);color:#fff;
             display:flex;align-items:center;justify-content:center;flex:0 0 auto}
.brand .nm{font-weight:800;font-size:1.1rem;letter-spacing:-.01em;line-height:1.15}
.brand small{display:block;font-weight:500;font-size:.78rem;opacity:.65;letter-spacing:.02em}

div[class*="st-key-card_"]{background:var(--kd-card);border:1px solid var(--kd-line);border-radius:16px;
                           padding:18px 20px 14px;margin-bottom:.9rem}
.ct{font-weight:700;font-size:1.05rem;letter-spacing:-.005em}
.cs{opacity:.65;font-size:.85rem;margin:2px 0 10px;line-height:1.4}

/* карточки показателей: одинаковая структура и высота */
[data-testid="stHorizontalBlock"]{align-items:stretch}
.kpi{background:var(--kd-card);border:1px solid var(--kd-line);border-radius:16px;padding:16px 18px 15px;
     height:100%;min-height:168px;margin-bottom:.7rem;display:flex;flex-direction:column}
.kpi .top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;min-height:34px}
.kpi .l{font-size:.85rem;opacity:.7;font-weight:500;line-height:1.3}
.chip{width:34px;height:34px;border-radius:10px;display:flex;align-items:center;justify-content:center;
      flex:0 0 auto;background:rgba(123,135,153,.16);color:var(--kd-info)}
.chip.bad{background:rgba(229,72,77,.15);color:var(--kd-bad)}.chip.warn{background:rgba(224,144,42,.16);color:var(--kd-warn)}
.chip.good{background:rgba(47,163,107,.16);color:var(--kd-good)}
.kpi .v{font-size:clamp(1.05rem,.6rem + 1.4vw,2rem);font-weight:800;line-height:1.1;margin-top:10px;letter-spacing:-.02em;white-space:normal;overflow-wrap:anywhere}
.kpi .s{font-size:.78rem;opacity:.65;margin-top:6px;line-height:1.35;min-height:2.7em}
.kpi .bar{height:5px;background:var(--kd-track);border-radius:3px;margin-top:auto;position:relative}
.kpi .bar.ph{visibility:hidden}
.kpi .bar>i{display:block;height:100%;background:var(--kd-fill);border-radius:3px}
.kpi .bar>b{position:absolute;top:-3px;width:2px;height:11px;background:currentColor;opacity:.85}
.kpi.bad .bar>i{background:var(--kd-bad)}.kpi.good .bar>i{background:var(--kd-good)}.kpi.warn .bar>i{background:var(--kd-warn)}
.note{display:flex;gap:14px;align-items:flex-start;background:var(--kd-card);border:1px solid var(--kd-line);
      border-radius:16px;padding:16px 18px;margin:4px 0 14px}
.note .t{font-weight:700;font-size:1.05rem}
.note .d{opacity:.7;margin-top:3px;font-size:.92rem;line-height:1.45}
.alert{display:flex;gap:10px;align-items:flex-start;border-radius:12px;padding:9px 12px;margin:0 0 8px;
       font-size:.88rem;line-height:1.4;background:var(--kd-card);border:1px solid var(--kd-line)}
.alert .dot{width:8px;height:8px;border-radius:50%;margin-top:6px;flex:0 0 auto;background:var(--kd-info)}
.alert.critical .dot{background:var(--kd-bad)}.alert.warning .dot{background:var(--kd-warn)}.alert.ok .dot{background:var(--kd-good)}
.alert .tm{opacity:.65;font-variant-numeric:tabular-nums;font-weight:600;margin-right:6px}
.alert .lv{font-weight:700}
.who{font-size:.82rem;opacity:.65;margin:2px 0 8px}
.hint{opacity:.7;font-size:.92rem;line-height:1.45;padding:2px 0 10px}

[data-testid="stExpander"]{background:var(--kd-card);border:1px solid var(--kd-line) !important;border-radius:14px}
[data-testid="stExpander"] summary{font-weight:600}
button[data-baseweb="tab"]{font-weight:600}
.stButton>button,.stDownloadButton>button{border-radius:10px;font-weight:600}
[data-testid="stAlert"]{border-radius:12px}
.login-wrap{max-width:460px;margin:2.5rem auto 0}
@media (max-width:640px){
  .block-container{padding:4.2rem .8rem 3rem}
  h1{font-size:1.4rem}
  .kpi{padding:12px 14px;min-height:0} .kpi .v{font-size:clamp(1.05rem,1.55rem,1.55rem)} .kpi .s{min-height:0}
  div[class*="st-key-card_"]{padding:14px 14px 10px}
  button[data-baseweb="tab"]{padding:8px 10px;font-size:14px}
}

/* личный кабинет и календарь смен */
/* пока страница перезагружается, Streamlit гасит элементы; для шапки кабинета этого не нужно */
div[class*="st-key-card_profile"] [data-stale="true"],div[class*="st-key-card_profile"][data-stale="true"]{opacity:1!important;transition:none!important}
div[class*="st-key-card_profile_head"]{padding:22px 24px 22px}
div[class*="st-key-card_profile_head"] [data-testid="stMarkdownContainer"],
div[class*="st-key-card_profile_head"] [data-testid="stMarkdownContainer"] p{margin:0!important}
div[class*="st-key-card_profile_head"] [data-testid="stElementContainer"]{margin:0!important}
.pf-row{display:flex;align-items:center;gap:22px}
.avatar,.pf-row img{width:96px;height:96px;min-width:96px;border-radius:50%;object-fit:cover;display:block}
.avatar{background:var(--kd-accent);color:#fff;display:flex;align-items:center;justify-content:center;
        font-weight:800;font-size:2rem;letter-spacing:.02em}
@media (max-width:640px){.pf-row{gap:14px}div[class*="st-key-card_profile_head"]{padding:16px 16px}.avatar,.pf-row img{width:72px;height:72px;min-width:72px;font-size:1.5rem}}
div[class*="st-key-card_profile_head"] img{border-radius:50%;object-fit:cover}
.pf-name{font-weight:800;font-size:1.3rem;letter-spacing:-.01em}
.pf-sub{opacity:.7;font-size:.9rem;margin-top:2px}
.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px}
.cal-h{text-align:center;font-weight:700;font-size:.8rem;opacity:.65;padding:2px 0}
.cal-c{border:1px solid var(--kd-line);border-radius:10px;min-height:74px;padding:6px 7px;display:flex;
       flex-direction:column;gap:3px;font-size:.78rem;background:var(--kd-card)}
.cal-c b{font-size:.85rem}
.cal-e{border:none;background:transparent}
.cal-today{border:2px solid var(--kd-accent)}
.cal-s{display:inline-block;border-radius:6px;padding:1px 6px;color:#fff;font-weight:600;font-size:.72rem;width:fit-content}
.cal-s.s1{background:#2f6fdb}.cal-s.s2{background:#e0902a}.cal-s.s3{background:#6b5bd2}
.cal-m{opacity:.75}.cal-off{opacity:.4}
@media (max-width:640px){.cal{gap:3px}.cal-c{min-height:58px;padding:4px;font-size:.68rem}.cal-s{padding:0 3px;font-size:.62rem}}
</style>
"""


def inject_css(theme: str = "light") -> None:
    st.markdown(build_css(theme), unsafe_allow_html=True)


def box(name: str):
    """Карточка-контейнер (одинаковый вид для графиков, таблиц, списков). name — уникальное имя."""
    return st.container(key=f"card_{name}")


def head(title: str, sub: str = "") -> None:
    e = html.escape
    s = f"<div class='cs'>{e(sub)}</div>" if sub else "<div style='height:8px'></div>"
    st.markdown(f"<div class='ct'>{e(title)}</div>{s}", unsafe_allow_html=True)


def kpi_card(label: str, value: str, sub: str = "", tone: str = "", bar: Optional[float] = None,
             mark: Optional[float] = None, help: str = "", icon: str = "") -> str:
    """Карточка показателя. tone: '' | 'bad' | 'warn' | 'good' окрашивает только значок и шкалу."""
    e = html.escape
    if bar is not None:
        w = max(0.0, min(bar, 1.0)) * 100
        m = f"<b style='left:{max(0.0, min(mark, 1.0)) * 100:.1f}%'></b>" if mark is not None else ""
        bar_html = f"<div class='bar'><i style='width:{w:.1f}%'></i>{m}</div>"
    else:
        bar_html = "<div class='bar ph'></div>"
    sub_html = f"<div class='s'>{e(sub) if sub else '&nbsp;'}</div>"
    title = f" title='{e(help, quote=True)}'" if help else ""
    chip = f"<div class='chip {tone}'>{icon_svg(icon)}</div>" if icon else ""
    return (f"<div class='kpi {tone}'{title}><div class='top'><div class='l'>{e(label)}</div>{chip}</div>"
            f"<div class='v'>{e(value)}</div>{sub_html}{bar_html}</div>")


_BANNER_ICON = {"bad": "alert", "warn": "alert", "good": "check", "": "activity"}


def banner(tone: str, title: str, text: str = "") -> str:
    e = html.escape
    d = f"<div class='d'>{e(text)}</div>" if text else ""
    return (f"<div class='note'><div class='chip {tone}'>{icon_svg(_BANNER_ICON.get(tone, 'activity'))}</div>"
            f"<div><div class='t'>{e(title)}</div>{d}</div></div>")


ALERT_LABEL = {"critical": "Важно", "warning": "Внимание", "info": "Информация", "ok": "Хорошо"}


def alert_html(level: str, when: str, text: str) -> str:
    e = html.escape
    return (f"<div class='alert {level}'><span class='dot'></span><div><span class='tm'>{e(when)}</span>"
            f"<span class='lv'>{ALERT_LABEL.get(level, '')}.</span> {e(text)}</div></div>")
