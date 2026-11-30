"""Разбор смены с ИИ — веб-приложение (Streamlit).

Запуск:  streamlit run app.py
Вход: учётная запись (демо-аккаунты показаны на экране входа). Права зависят от роли, все правки
причин остановок записываются с именем автора и попадают в журнал.
"""
from __future__ import annotations

import base64
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
import streamlit as st

from ai_reasoning import AIResult, classify, current_mode, effective_category
from analytics import detect_slow_series
import auth as auth_mod
import i18n
import schedule as sched
from auth import (AuthError, DEMO_USERS, ROLES, can, create_user, authenticate, init_db, list_audit,
                  list_users, log_action, reset_password, role_title, set_role, short_name)
from assistant import SUGGESTIONS, Facts, answer
from charts import (CHART_CONFIG, cycle_chart, fleet_chart, machine_compare_chart, loss_waterfall, money_chart, oee_compare_chart, reasons_chart,
                    timeline_figure)
from config import CATEGORIES, CAT_CLARIFY, CAT_OTHER, DATA_DIR
import fleet as fleet_mod
from conflicts import conflict_log
import store
from data_loader import DataLoadError, get_shift_row
from decisions import (load_decisions, migrate_json, minutes_by_reason, reset_decisions,
                       resolve_categories, save_decision)
from forecast import (PERIODS, Assumptions, defect_what_if, fmt_money, money_table, recommendations,
                      scenario)
from live import Replay
from oee_calc import OEEResult, compute_shift_oee
from stops import build_stops
from timefmt import fmt_dt, fmt_span
from summary import (OEE_REFERENCE, build_report_html, fmt_int, fmt_min, fmt_num, fmt_pct,
                     pieces_losses, plan_completion, reasons_sentence, stops_export, verdict)
from ui import alert_html, banner, box, head, icon_svg, inject_css, kpi_card, theme_type

st.set_page_config(page_title="Разбор смены", page_icon=":material/factory:", layout="wide",
                   initial_sidebar_state="collapsed")
i18n.install()
THEME = theme_type()
inject_css(THEME)
init_db()
sched.init_schedule()

DATASET_LABELS = {"basic": "Базовый набор (смена S01)", "unseen": "Дополнительные смены (S11, S12)",
                  "demo": "Демо с известными ответами (3 смены)"}
SPEEDS = [30, 60, 120, 300, 600]
STATUS_BADGE = {"confirmed": "подтверждено", "corrected": "выбрано вручную",
                "ai": "предложено ИИ", "clarify": "нужно решение"}


# ------------------------------------------------------------------ вспомогательное
@st.cache_resource(show_spinner=False)
def prepare_storage() -> bool:
    """Один раз за запуск сервера: таблицы базы, встроенные наборы данных, перенос старых записей мастера."""
    store.init_store()
    store.ensure_builtin(DATA_DIR, DATASET_LABELS)
    migrate_json()
    return True


@st.cache_data(show_spinner=False)
def cached_load(dataset_id: str, version: str):
    """Данные набора из базы; version меняется при дозагрузке — кэш обновляется."""
    return store.load_dataset(dataset_id)


@st.cache_data(show_spinner=False)
def cached_fleet(dataset_id: str, version: str):
    """Результаты по сменам набора читаются из базы (таблица shift_results): они посчитаны при загрузке данных."""
    return store.load_results(dataset_id)


@st.cache_resource(ttl=86400, show_spinner=False)
def monthly_maintenance() -> None:
    """Раз в сутки проверяет, не пора ли очистить старые данные (сама очистка идёт не чаще раза в 30 дней)."""
    store.run_monthly_purge()


def md_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("*", "\\*").replace("_", "\\_").replace("`", "\\`")


def clicked_stop(event):
    """id остановки, по которой кликнули на таймлайне (или None)."""
    try:
        for p in event["selection"]["points"]:
            cd = p.get("customdata")
            if cd:
                return cd[0]
    except Exception:  # noqa: BLE001 — разные версии Streamlit отдают событие по-разному
        return None
    return None


ICON_BY_LABEL = {
    "План, годных": "target", "Принято годных": "package", "Недовыпуск": "down", "Брак": "x", "OEE": "gauge",
    "Доступность": "clock", "Производительность": "activity", "Качество": "check", "Потери скорости": "wrench",
    "Выполнение плана": "target", "Простои": "clock", "Доля брака": "x", "Выпущено": "package",
    "Прогноз к концу смены": "down", "Доступность сейчас": "clock", "Производительность сейчас": "activity",
    "OEE итог": "gauge", "Доступность × Производительность": "gauge",
}



def lang_switch(where, key: str) -> None:
    """Переключатель языка. Выбор хранится в сессии; перевод делает слой i18n."""
    codes = list(i18n.LANGS)
    cur = st.session_state.get(i18n.SESSION_KEY, "ru")
    pick = where.radio("Язык / Тіл", codes, index=codes.index(cur), horizontal=True,
                       format_func=i18n.LANGS.get, key=key, label_visibility="collapsed")
    if pick != cur:
        st.session_state[i18n.SESSION_KEY] = pick
        st.rerun()


def card(col, *args, **kwargs):
    kwargs.setdefault("icon", ICON_BY_LABEL.get(args[0], "info"))
    col.markdown(kpi_card(*args, **kwargs), unsafe_allow_html=True)


def chart(fig, **kw):
    return st.plotly_chart(fig, config=CHART_CONFIG, **kw)


def author_text(dec: Optional[dict]) -> str:
    """«Записал: Иванов А. (Мастер смены), 28.11 10:15»."""
    if not dec:
        return ""
    name = short_name(dec.get("by_name") or "") or dec.get("by") or "не указан"
    role = ROLES.get(dec.get("by_role", ""), "")
    try:
        when = f", {datetime.fromisoformat(dec['ts']):%d.%m %H:%M}"
    except (KeyError, ValueError):
        when = ""
    return f"Записал: {name}" + (f" ({role})" if role else "") + when


# ------------------------------------------------------------------ вход и регистрация
def login_screen() -> None:
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        lang_switch(st, "lang_login")
        st.title("Разбор смены")
        st.caption("Помогает понять, почему станок не выполнил план. Войдите, чтобы продолжить.")
        t_in, t_reg = st.tabs(["Вход", "Регистрация"])
        with t_in:
            with st.form("login_form"):
                username = st.text_input("Логин")
                password = st.text_input("Пароль", type="password")
                go = st.form_submit_button("Войти", type="primary")
            if go:
                found = authenticate(username, password)
                if found:
                    st.session_state["user"] = found
                    log_action(found, "login")
                    st.rerun()
                else:
                    st.error("Неверный логин или пароль.")
        with t_reg:
            st.caption("Новая учётная запись получает роль «Оператор». Повысить роль может только администратор.")
            with st.form("register_form"):
                full = st.text_input("Фамилия и имя")
                login = st.text_input("Логин (латиница)", help="3–32 символа: буквы, цифры, точка, дефис.")
                pw1 = st.text_input("Пароль (от 6 символов)", type="password")
                pw2 = st.text_input("Повторите пароль", type="password")
                reg = st.form_submit_button("Создать учётную запись")
            if reg:
                try:
                    new = create_user(login, full, pw1, role="operator", password2=pw2)
                except AuthError as exc:
                    st.error(str(exc))
                else:
                    log_action(new, "register")
                    st.session_state["user"] = new
                    st.rerun()
        with st.expander("Демонстрационные аккаунты"):
            st.dataframe(pd.DataFrame(
                [(u, p, ROLES[r], n) for u, n, r, p, _ in DEMO_USERS],
                columns=["Логин", "Пароль", "Роль", "Сотрудник"]), hide_index=True)
            st.caption("Оператор вносит причины остановок; мастер смены ещё и подтверждает их пачкой и видит отчёты; "
                       "руководитель смотрит отчёты и журнал; администратор управляет пользователями. "
                       "Перед пилотом демо-аккаунты удаляются.")
    st.stop()


user = st.session_state.get("user")
if not user and auth_mod.demo_mode():
    # Демо-режим (для жюри): сразу открываем приложение под ролью мастера; роль переключается в меню.
    # Для пилота KDR_DEMO_MODE=0: тогда показывается обычный вход по логину и паролю.
    user = st.session_state["user"] = auth_mod.demo_user("master")
if not user:
    login_screen()

# ------------------------------------------------------------------ верхняя панель
with st.container(key="topbar"):
    c_brand, c_menu = st.columns([6, 1])
    c_brand.markdown(
        f"<div class='brand'><div class='logo'>{icon_svg('gauge', 22)}</div><div class='nm'>Разбор смены"
        f"<small>{short_name(user['full_name'])} · {role_title(user)}</small></div></div>",
        unsafe_allow_html=True)
    with c_menu.popover("Меню", icon=":material/menu:"):
        st.markdown(f"**{user['full_name']}**")
        st.caption(f"{role_title(user)} · логин {user['username']}")
        if auth_mod.demo_mode():
            # Переключатель ролей для показа: у каждой роли свои права (какие вкладки и действия доступны).
            roles = list(ROLES)
            new_role = st.radio("Роль (демо-режим)", roles, index=roles.index(user["role"]),
                                format_func=ROLES.get, key="demo_role")
            if new_role != user["role"]:
                st.session_state["user"] = auth_mod.demo_user(new_role)
                st.rerun()
            st.caption("Демо-режим: вход без пароля. Для пилота включается вход по логину и паролю.")
        lang_switch(st, "lang_menu")
        st.caption("Казахский перевод выполнен через переводчик. Объяснения ИИ и сообщения станков остаются на русском.")
        has_key = bool(os.getenv("OPENAI_API_KEY"))
        mode_override = None
        if can(user, "ai_mode"):
            options = {"Обученная модель + правила": "ml", "Только правила": "mock"}
            if has_key:
                options = {"Языковая модель (облако)": "openai", **options}
            default = list(options.values()).index(current_mode()) if current_mode() in options.values() else 0
            pick = st.radio("Как определять причину", list(options), index=default)
            mode_override = options[pick]
        engine_now = mode_override or current_mode()
        st.caption("ИИ: " + {"openai": "языковая модель",
                             "ml": "обученный классификатор текста и правила (работают без интернета)"}.get(
                                 engine_now, "встроенные правила (работают без интернета)"))
        reset_clicked = can(user, "reset_demo") and st.button("Сбросить причины этой смены",
                                                              help="Для повторной демонстрации.")
        st.caption("Тема оформления: меню Streamlit (три точки справа вверху) → Settings → Theme.")
        if not auth_mod.demo_mode() and st.button("Выйти", key="logout"):
            log_action(user, "logout")
            st.session_state.clear()
            st.rerun()

# ------------------------------------------------------------------ данные и смена
prepare_storage()
monthly_maintenance()
dsets = store.list_datasets()
if dsets.empty:
    st.error("В базе нет ни одного набора данных. Положите CSV в папку data/ или загрузите файлы вкладкой «Данные».")
    st.stop()
ds_titles = dict(zip(dsets["id"], dsets["title"]))
if st.session_state.get("ds_pending") in ds_titles:        # после загрузки сразу открываем новый набор
    st.session_state["ds_active"] = st.session_state.pop("ds_pending")
if st.session_state.get("ds_active") not in ds_titles:
    st.session_state.pop("ds_active", None)
c_ds, c_sh = st.columns([1, 2])
ds_id = c_ds.selectbox("Набор данных", list(ds_titles), format_func=lambda i: ds_titles[i], key="ds_active")

try:
    data = cached_load(ds_id, store.dataset_version(ds_id))
except DataLoadError as exc:
    st.error(f"Не удалось загрузить данные. {exc}")
    st.stop()
except Exception as exc:  # noqa: BLE001
    st.error(f"Непредвиденная ошибка при чтении данных: {exc}")
    st.stop()

shifts = data["shifts"].sort_values("start")
pairs = list(zip(shifts["machine_id"], shifts["shift_id"]))


def pair_label(p):
    row = get_shift_row(data, p[0], p[1])
    prod = f" · {row['product']}" if row is not None and "product" in row else ""
    when = f"{row['start']:%d.%m.%Y} · " if row is not None else ""
    return f"{when}{p[1]} · {p[0]}{prod}"


machine, shift = c_sh.selectbox("Смена", pairs, format_func=pair_label)

if reset_clicked:
    reset_decisions(machine, shift, ds_id)
    log_action(user, "reset_reasons", shift)
    for k in [k for k in st.session_state if str(k).startswith(("rad_", "det_"))]:
        del st.session_state[k]
    st.session_state["flash"] = "Причины смены сброшены."
    st.rerun()

try:
    res: OEEResult = compute_shift_oee(data, machine, shift)
except DataLoadError as exc:
    st.error(f"Не удалось рассчитать смену. {exc}")
    st.stop()

shift_row = get_shift_row(data, machine, shift)
states = data.for_shift("states", machine, shift)
cycles = data.for_shift("cycles", machine, shift)
stops = build_stops(data, machine, shift)

ai = {}
with st.spinner("ИИ разбирает остановки…"):
    for _, s in stops[stops["kind"] == "STOP"].iterrows():
        ai[s["stop_id"]] = classify(s["message"], s["note"], mode=mode_override)

decisions = load_decisions(machine, shift, ds_id)
resolved = resolve_categories(stops, ai, decisions)
reasons = minutes_by_reason(resolved)
start_label = (f"{shift_row['start']:%d.%m.%Y}, {shift_row['start']:%H:%M}–{shift_row['end']:%H:%M}"
               if shift_row["start"].date() == shift_row["end"].date()
               else f"{fmt_dt(shift_row['start'])} – {fmt_dt(shift_row['end'])}")
comp = plan_completion(res)

machine_cfg = store.get_machine(machine)                # цена, смены и дни именно этого станка
assumptions = fleet_mod.machine_assumptions(machine_cfg)
slow_series = detect_slow_series(cycles, res.ideal_cycle_s) if not cycles.empty else pd.DataFrame()
unconfirmed = int(resolved["status"].isin(["ai", "clarify"]).sum())
recs = recommendations(res, reasons, slow_series, assumptions, unconfirmed)
facts = Facts(res, reasons, resolved, slow_series, recs, assumptions)

flash = st.session_state.pop("flash", None)
if flash:
    st.toast(flash)

st.title(f"Смена {shift} · станок {machine}")
st.caption(f"{res.product} · {start_label}")


# ------------------------------------------------------------------ запись причины
def ai_category_for_log(a: Optional[AIResult]) -> str:
    return a.category if (a is not None and not a.conflict) else CAT_CLARIFY


def decision_widget(sid: str, a: Optional[AIResult], dec: Optional[dict], span: str, suffix: str = "") -> None:
    """Причина остановки: кто записал и что именно; для «иное» нужно описание."""
    if dec:
        st.markdown(f"<div class='who'>{author_text(dec)}</div>", unsafe_allow_html=True)
        if dec.get("detail"):
            st.markdown("**Что именно:** " + md_escape(dec["detail"]))
    if not can(user, "edit_reason"):
        st.caption("Режим просмотра. Причины записывают оператор и мастер смены.")
        return
    if dec and dec.get("category") in CATEGORIES:
        default = CATEGORIES.index(dec["category"])
    elif a is not None and not a.conflict and a.category in CATEGORIES:
        default = CATEGORIES.index(a.category)
    else:
        default = None
    choice = st.radio("Причина остановки", CATEGORIES, index=default, horizontal=True,
                      key=f"rad_{machine}_{shift}_{sid}{suffix}")
    detail = ""
    if choice == CAT_OTHER:
        detail = st.text_input("Что именно произошло (обязательно)", value=(dec or {}).get("detail", ""),
                               max_chars=200, key=f"det_{machine}_{shift}_{sid}{suffix}",
                               placeholder="Например: отключили электричество на участке")
    detail = detail.strip()
    need_detail = choice == CAT_OTHER and len(detail) < 3
    same_as_ai = a is not None and (not a.conflict) and choice == a.category
    already = bool(dec) and dec.get("category") == choice and (dec.get("detail", "") == detail)
    label = "Подтвердить причину" if same_as_ai else "Сохранить причину"
    if st.button(label, key=f"btn_{machine}_{shift}_{sid}{suffix}", type="primary",
                 disabled=(choice is None or already or need_detail)):
        ai_cat = ai_category_for_log(a)
        try:
            save_decision(machine, shift, sid, choice, ai_cat, user=user, detail=detail, dataset=ds_id)
        except ValueError as exc:
            st.error(str(exc))
        else:
            old = dec["category"] if dec else (f"ИИ: {ai_cat}" if ai_cat != CAT_CLARIFY else "не выбрана")
            log_action(user, "reason_changed" if dec else "reason_saved", shift, sid,
                       {"old": old, "new": choice, "detail": detail})
            st.session_state["flash"] = f"Сохранено: {span} — {choice}"
            st.session_state["selected_stop"] = None
            st.rerun()
    if need_detail:
        st.caption("Для причины «иное» опишите, что именно произошло.")
    elif already:
        st.caption("Эта причина уже сохранена.")


def message_and_note(message: str, note: str) -> None:
    left, right = st.columns(2)
    left.markdown("**Станок сообщил**")
    left.markdown("> " + (md_escape(message) if message else "_сообщения нет_"))
    right.markdown("**Заметка смены**")
    right.markdown("> " + (md_escape(note) if note else "_заметки нет_"))


def ai_box(a: AIResult) -> None:
    if a.conflict:
        st.warning(a.explanation)
    else:
        st.success(f"Вероятная причина — **{a.category}**. {a.explanation}")
    st.caption("Подсказка ИИ: " + {"openai": "языковая модель", "ml": "обученный классификатор текста и правила"}.get(
        a.engine.split(" ")[0], "встроенные правила")
               + (" (облако недоступно, использованы правила)" if "откат" in a.engine else ""))


def stop_title(span: str, minutes: float, category: str, status: str, dec: Optional[dict]) -> str:
    cat = category
    if dec and dec.get("detail"):
        d = dec["detail"]
        cat = f"{category}: {d[:36] + '…' if len(d) > 36 else d}"
    who = f" · {short_name(dec.get('by_name') or '')}" if dec and dec.get("by_name") else ""
    return f"{span} · {fmt_min(minutes)} · {cat} · {STATUS_BADGE.get(status, '')}{who}"


# ================================================================== вкладка: смена
def tab_main() -> None:
    if res.shortfall and res.shortfall > 0:
        st.markdown(banner("bad", "План не выполнен", verdict(res).split("не выполнен: ", 1)[-1]),
                    unsafe_allow_html=True)
    elif res.good is not None:
        st.markdown(banner("good", "План выполнен", verdict(res).split("выполнен: ", 1)[-1]), unsafe_allow_html=True)
    else:
        st.info(verdict(res))
    if not res.is_complete:
        st.error(f"Связь со станком пропадала на {fmt_min(res.unknown_min)}. Данными покрыто "
                 f"{fmt_num(res.coverage_pct)} % планового времени, поэтому доступность, "
                 "производительность и OEE не рассчитываются, чтобы не показать неверное число.")

# Верхний ряд: итоги смены. Все значения считает oee_calc.calculate() по таблицам БД (набор выбран вверху страницы):
#  - План = hist_shifts.target_good (сменное задание);
#  - Принято годных = hist_quality.produced - hist_quality.rejected (строка scope = whole_shift);
#  - Недовыпуск = max(0, План - Принято годных);
#  - Брак = hist_quality.rejected.
    c = st.columns(4)
    card(c[0], "План, годных", f"{fmt_int(res.target_good)} шт", sub="сменное задание", help="Сменное задание (target_good).")
    card(c[1], "Принято годных", f"{fmt_int(res.good)} шт",
         sub="" if comp is None else f"{fmt_pct(comp)} от плана",
         tone="good" if (res.shortfall == 0 and res.good is not None) else "",
         bar=None if comp is None else min(comp, 1.0), help="Выпуск минус брак по сводке качества.")
    card(c[2], "Недовыпуск", f"{fmt_int(res.shortfall)} шт", sub="план минус годные",
         tone="bad" if (res.shortfall or 0) > 0 else "")
    card(c[3], "Брак", f"{fmt_int(res.rejected)} шт",
         sub="" if not res.produced else f"{fmt_pct(res.rejected / res.produced)} из {fmt_int(res.produced)} выпущенных")
    series = detect_slow_series(cycles, res.ideal_cycle_s) if not cycles.empty else pd.DataFrame()
    c = st.columns(4)
# Второй ряд: OEE и его три части. Формулы (каждый шаг виден на вкладке «Расчёт»):
#  - Доступность = время RUN / плановое время (hist_states, hist_shifts.planned_seconds);
#  - Производительность = выпущено * (ideal_cycle_s / active_cavities) / время RUN
#    (hist_quality.produced, hist_shifts.ideal_cycle_s и active_cavities);
#  - Качество = годные / выпущено (hist_quality);
#  - OEE = Доступность * Производительность * Качество. Если была потеря связи (NO_SIGNAL), части не считаются.
    card(c[0], "OEE", fmt_pct(res.oee), sub="черта на шкале — ориентир 85 %",
         bar=res.oee, mark=OEE_REFERENCE,
         help="Общая эффективность оборудования = Доступность × Производительность × Качество. "
              "Показывает, какую долю возможного выпуска за плановое время составили годные изделия.")
    card(c[1], "Доступность", fmt_pct(res.availability), sub=f"работал {fmt_min(res.run_min)} из {fmt_min(res.planned_min)}",
         bar=res.availability, help="Доля планового времени, когда станок работал.")
    card(c[2], "Производительность", fmt_pct(res.performance), sub="от идеального темпа, пока работал",
         bar=res.performance, help="Какую долю от идеального темпа выдавал станок, пока работал.")
    card(c[3], "Качество", fmt_pct(res.quality), sub="доля годных среди выпущенных", bar=res.quality)

    with box("timeline"):
        head("Как прошла смена", "Серые блоки — станок работал; цветные — остановки (цвет показывает причину). Нажмите на цветной блок, чтобы открыть остановку.")
        event = chart(timeline_figure(states, resolved, shift_row["start"], shift_row["end"], theme=THEME),
                      key=f"tl_{machine}_{shift}", on_select="rerun", selection_mode="points")
        clicked = clicked_stop(event)
        if clicked and clicked != st.session_state.get("last_click"):
            st.session_state["selected_stop"] = clicked
        st.session_state["last_click"] = clicked

    stop_rows = resolved[resolved["kind"] == "STOP"]
    total_stop = float(stop_rows["minutes"].sum())
    n_stops = len(stop_rows)
    decided = int(stop_rows["status"].isin(["confirmed", "corrected"]).sum())
    with box("stops"):
        head(f"Остановки: {n_stops}, всего {fmt_min(total_stop)}")
        if n_stops:
            st.progress(decided / n_stops, text=f"Причина записана: {decided} из {n_stops}")
        pending_ai = [r["stop_id"] for _, r in stop_rows.iterrows()
                      if r["status"] == "ai" and ai[r["stop_id"]].category != CAT_OTHER]
        if pending_ai and can(user, "bulk_accept") and st.button(
                f"Принять все предложения ИИ ({len(pending_ai)})",
                help="Подтвердит только остановки, где станок и заметка согласуются."):
            for sid in pending_ai:
                save_decision(machine, shift, sid, ai[sid].category, ai[sid].category, user=user, dataset=ds_id)
            log_action(user, "bulk_accept", shift, "", {"count": len(pending_ai)})
            st.session_state["flash"] = f"Подтверждено остановок: {len(pending_ai)}"
            st.rerun()

        for _, s in resolved.sort_values("start").iterrows():
            sid = s["stop_id"]
            span = fmt_span(s["start"], s["end"])
            if s["kind"] == "NO_SIGNAL":
                st.info(f"Нет связи со станком {span} ({fmt_min(s['minutes'])}). Данных нет — причину не определяем.")
                continue
            a = ai[sid]
            dec = decisions.get(sid)
            needs_attention = s["status"] in ("clarify", "ai") and can(user, "edit_reason")
            with st.expander(stop_title(span, s["minutes"], s["category"], s["status"], dec),
                             expanded=needs_attention or st.session_state.get("selected_stop") == sid):
                message_and_note(s["message"], s["note"])
                ai_box(a)
                decision_widget(sid, a, dec, span)

    with box("reasons"):
        head("Простои по причинам")
        left, right = st.columns([3, 2])
        if total_stop > 0:
            with left:
                chart(reasons_chart(reasons, theme=THEME), key=f"rs_{machine}_{shift}")
            table = reasons[reasons["minutes"] > 0].copy()
            table["Доля"] = table["minutes"] / total_stop
            right.dataframe(pd.DataFrame({
                "Причина": table["category"],
                "Минут": table["minutes"].round(0).astype(int),
                "Доля": table["Доля"].map(lambda v: fmt_pct(v, 0)),
            }), hide_index=True)
            right.caption(f"Всего простой: **{fmt_min(total_stop)}**. При исправлении причины это число "
                          "не меняется — минуты переходят из одной причины в другую.")
            if int(stop_rows["status"].isin(["ai", "clarify"]).sum()):
                right.caption("Причины со статусом «предложено ИИ» и «нужно решение» ещё никто не подтвердил.")
        else:
            left.info("Остановок в плановое время не было.")

    with box("speed"):
        head("Скорость станка")
        if cycles.empty:
            st.info("Данных о циклах нет (cycles.csv) — скорость станка не анализируется.")
        else:
            st.caption("Каждая точка — один цикл. Оранжевые — циклы заметно дольше нормы; "
                       "подсвеченные полосы — серии замедления.")
            chart(cycle_chart(cycles, res.ideal_cycle_s, shift_row["start"], shift_row["end"],
                              series=series, theme=THEME), key=f"cy_{machine}_{shift}")
            if len(series):
                lost = float(series["lost_min"].sum())
                extra = f" Потеря производительности по расчёту — {fmt_min(res.loss_speed_min)}." if res.loss_speed_min else ""
                st.markdown(f"Найдено **{len(series)}** серий замедления, вместе они отняли **{fmt_min(lost)}** "
                            f"рабочего времени.{extra}")
                st.dataframe(pd.DataFrame({
                    "С": series["start"].dt.strftime("%d.%m %H:%M"), "До": series["end"].dt.strftime("%d.%m %H:%M"),
                    "Циклов подряд": series["n_cycles"],
                    "Цикл, с": series["typical_cycle_s"].map(lambda v: f"{v:g}"),
                    "Норма, с": f"{res.ideal_cycle_s:g}", "Потеряно, мин": series["lost_min"].round(0).astype(int),
                }), hide_index=True)
            else:
                st.success("Замедленных серий не найдено.")


# ================================================================== вкладка: онлайн
def tab_live() -> None:
    head("Онлайн-режим: смена «как будто идёт прямо сейчас»")
    st.caption("Эмулятор станка передаёт события по мере работы, как будут передавать реальные станки: "
               "цикл завершён, станок остановился, пришло сообщение, сделана заметка. "
               "Показатели и тревоги обновляются на каждом событии.")

    live_key = (ds_id, machine, shift, mode_override)
    if st.session_state.get("live_key") != live_key:
        st.session_state["replay"] = Replay(data, machine, shift, speed=120, mode=mode_override)
        st.session_state["live_key"] = live_key
    rp: Replay = st.session_state["replay"]

    b1, b2, b3 = st.columns([1.3, 1, 2.2])
    run_label = "Пауза" if rp.running else ("Показать заново" if rp.done else "Запустить смену")
    if b1.button(run_label, type="primary", key="live_toggle",
                 icon=":material/pause:" if rp.running else ":material/play_arrow:"):
        if rp.running:
            rp.pause()
        elif rp.done:
            rp.reset()
            rp.start()
        else:
            rp.start()
    if b2.button("Сначала", key="live_reset", icon=":material/replay:"):
        rp.reset()
    speed = b3.selectbox("Скорость", SPEEDS, index=SPEEDS.index(int(rp.speed)) if int(rp.speed) in SPEEDS else 2,
                         key="live_speed", format_func=lambda v: f"×{v} — смена за {rp.total_s / v / 60:.1f} мин")
    if speed != rp.speed:
        rp.tick()
        rp.speed = float(speed)
    st.session_state["live_was_running"] = rp.running

    def live_body():
        rp = st.session_state["replay"]
        rp.tick()
        snap = rp.state.snapshot(rp.sim_ts)
        stt = rp.state
        bad = snap.status in ("ОСТАНОВЛЕН", "НЕТ СВЯЗИ")
        title = snap.status + (f" · уже {snap.state_for_min:.0f} мин" if bad else "")
        st.markdown(banner("bad" if bad else "", title,
                           f"Время в смене {fmt_dt(snap.now, True)} · прошло {snap.elapsed_min:.0f} из {rp.total_s / 60:.0f} мин"),
                    unsafe_allow_html=True)
        st.progress(snap.progress)

        k = st.columns(5)
# Живая смена (live.LiveShiftState): метрики пересчитываются на каждом событии потока (цикл, остановка, сообщение);
# итог в конце проигрывания равен расчёту по таблицам. Прогноз к концу смены = текущий темп выпуска * оставшееся время.
        card(k[0], "Выпущено", f"{fmt_int(snap.produced)} шт",
             sub=f"за 10 мин: {fmt_int(snap.recent_rate_h)} шт/час, максимум {fmt_int(snap.ideal_rate_h)}")
        if snap.forecast_produced is not None:
            tone = "bad" if snap.max_possible < snap.target_good else ("warn" if snap.forecast_produced < snap.target_good else "")
            card(k[1], "Прогноз к концу смены", f"~{fmt_int(snap.forecast_produced)} шт",
                 sub=f"план {fmt_int(snap.target_good)}; предел при идеальной работе {fmt_int(snap.max_possible)}",
                 tone=tone, help="Выпуск при текущем темпе, до учёта брака.")
        else:
            card(k[1], "Прогноз к концу смены", "—", sub="появится после 45 минут смены")
        card(k[2], "Доступность сейчас", fmt_pct(snap.availability), bar=snap.availability,
             sub=f"простои {fmt_min(snap.stop_min)}")
        card(k[3], "Производительность сейчас", fmt_pct(snap.performance), bar=snap.performance,
             sub="от идеального темпа")
        if snap.oee is not None:
            card(k[4], "OEE итог", fmt_pct(snap.oee), bar=snap.oee, mark=OEE_REFERENCE, sub="брак учтён по сводке ОТК")
        else:
            card(k[4], "Доступность × Производительность", fmt_pct(snap.ap), bar=snap.ap,
                 sub="OEE без учёта брака; итог — после сводки ОТК")
        if snap.finished and snap.oee is not None:
            st.markdown(banner("good", f"Смена закончилась. Итоговый OEE — {fmt_pct(snap.oee, 2)}",
                               "Это то же число, что во вкладке «Смена»: поток событий и расчёт по файлам совпадают."),
                        unsafe_allow_html=True)
        elif snap.finished:
            st.info("Смена закончилась. Итоговый OEE не рассчитан: данные неполные.")

        live_res = pd.DataFrame([{
            "stop_id": x.stop_id,
            "category": (decisions[x.stop_id]["category"] if x.stop_id in decisions
                         else (effective_category(x.ai) if x.ai else CAT_CLARIFY)),
            "detail": decisions.get(x.stop_id, {}).get("detail", ""),
        } for x in stt.stops], columns=["stop_id", "category", "detail"])

        left, right = st.columns([3, 2])
        with left:
            with box("live_tl"):
                head("Смена по времени")
                chart(timeline_figure(stt.states_df(snap.now), live_res, rp.t0, rp.t_end, theme=THEME), key="live_tl")
            with box("live_cy"):
                head("Скорость циклов")
                chart(cycle_chart(stt.cycles_df(), stt.ideal_cycle_s, rp.t0, rp.t_end, theme=THEME), key="live_cy")
        with right:
            with box("live_alerts"):
                head("Тревоги и подсказки")
                if stt.alerts:
                    st.markdown("".join(alert_html(a.level, f"{a.ts:%d.%m %H:%M}", a.text)
                                        for a in reversed(stt.alerts[-8:])), unsafe_allow_html=True)
                else:
                    st.markdown("<div class='hint'>Пока всё в норме — тревог нет.</div>", unsafe_allow_html=True)
            with box("live_events"):
                head("События")
                last = list(reversed(stt.log[-10:]))
                if last:
                    st.dataframe(pd.DataFrame({"Время": [f"{t:%d.%m %H:%M:%S}" for t, _, _ in last],
                                               "Событие": [x for _, _, x in last]}), hide_index=True)
                if stt.cycles:
                    tail = stt.cycles[-3:]
                    st.caption("Последние циклы: " + "; ".join(f"№{n} — {d:.0f} с" for n, _, d, _ in tail))

        if stt.stops:
            with box("live_stops"):
                head("Остановки этой смены")
                for x in reversed(stt.stops):
                    span = fmt_span(x.start, x.end)
                    dec = decisions.get(x.stop_id)
                    cat = dec["category"] if dec else (effective_category(x.ai) if x.ai else "ждём сообщение станка")
                    who = f" · {short_name(dec.get('by_name') or '')}" if dec and dec.get("by_name") else ""
                    with st.expander(f"{span} · {x.minutes(snap.now):.0f} мин · {cat}{who}", expanded=(x.end is None)):
                        message_and_note(x.message, x.note)
                        if x.ai is not None:
                            ai_box(x.ai)
                        else:
                            st.info("Ждём сообщение станка, чтобы предложить причину.")
                        decision_widget(x.stop_id, x.ai, dec, span, suffix="_live")

        if rp.done and st.session_state.get("live_was_running"):
            st.session_state["live_was_running"] = False
            st.rerun()

    st.fragment(run_every=1.0 if rp.running else None)(live_body)()

    with st.expander("Что отслеживается и чего пока нельзя"):
        st.markdown("""
**Отслеживается (правила, понятные без ИТ-подготовки):**
- **замедление цикла** — подряд идёт 5 и более циклов дольше нормы более чем на 10 %;
- **затянувшаяся остановка** — больше 10 минут: напоминание указать причину;
- **причина остановки** — ИИ предлагает её по первому сообщению станка и уточняет, когда появится заметка;
  при противоречии или пустых записях просит выбрать причину самому;
- **связь** — потеря связи и ситуация «станок работает, а циклы не приходят»;
- **прогноз выпуска** — «план под угрозой» и «план уже недостижим даже при идеальной работе».

**Пока нельзя (и мы это не обещаем):**
- **Предсказывать поломку.** В выданных файлах замедление не предшествует остановкам, а сообщения станка приходят
  уже после остановки. Модель предсказания нужно обучать на накопленной истории реальных отказов и датчиков
  (температура, давление, вибрация). Поток событий и журнал уже готовы к этому.
- **Находить причины брака.** В данных есть только итоговая сводка ОТК, а не брак по циклам. Когда ОТК начнёт
  передавать события брака с номером цикла, их можно сопоставить с замедлениями и остановками.
""")


# ================================================================== вкладка: отчёт
def tab_report() -> None:
    head("Состояние станка за смену")
    if res.shortfall and res.shortfall > 0:
        st.markdown(banner("bad", "План не выполнен", verdict(res).split("не выполнен: ", 1)[-1]), unsafe_allow_html=True)
    else:
        st.markdown(banner("good" if res.good is not None else "", "Итог смены", verdict(res)), unsafe_allow_html=True)
    c = st.columns(4)
# Вкладка «Отчёт». Выполнение плана = годные / target_good (hist_quality, hist_shifts).
# Простои = сумма интервалов STOP из hist_states; причины берутся из decisions (выбор мастера) или из подсказки ИИ.
# Доля брака = rejected / produced (hist_quality).
    card(c[0], "Выполнение плана", fmt_pct(comp), bar=None if comp is None else min(comp, 1.0),
         tone="bad" if (comp is not None and comp < 1) else "good")
    card(c[1], "OEE", fmt_pct(res.oee), bar=res.oee, mark=OEE_REFERENCE,
         help=f"Для справки: ориентир мирового уровня — {fmt_pct(OEE_REFERENCE, 0)}.")
    card(c[2], "Простои", fmt_min(res.stop_min), sub=reasons_sentence(reasons))
    card(c[3], "Доля брака", fmt_pct(None if not res.produced else res.rejected / res.produced),
         sub="" if not res.produced else f"{fmt_int(res.rejected)} из {fmt_int(res.produced)} шт")

    stop_rows = resolved[resolved["kind"] == "STOP"]
    if len(stop_rows):
        done = int(stop_rows["status"].isin(["confirmed", "corrected"]).sum())
        st.caption(f"Причины остановок: записаны сотрудниками по {done} из {len(stop_rows)}; "
                   f"остальные пока только предложены ИИ. Автор каждой записи указан в таблице ниже.")

    if res.is_complete:
        with box("waterfall"):
            head("Куда ушло плановое время")
            chart(loss_waterfall(res, theme=THEME), key=f"wf_{machine}_{shift}")
            st.caption(f"Из {fmt_min(res.planned_min)} планового времени на годные изделия ушло "
                       f"{fmt_min(res.value_min)} ({fmt_pct(res.oee)}) — это и есть OEE.")
            loss = pieces_losses(res)
            st.markdown(f"**В штуках.** Теоретический максимум {fmt_int(loss['theoretical'])} шт − остановки "
                        f"{fmt_int(loss['stops'])} − работа медленнее нормы {fmt_int(loss['speed'])} − брак "
                        f"{fmt_int(loss['quality'])} = **{fmt_int(loss['good'])} годных**.")

    with box("rstops"):
        head("Остановки смены", "Причина, уточнение и автор записи по каждой остановке.")
        st.dataframe(stops_export(resolved), hide_index=True)

    # Сравнение станков. Станки делают разные изделия и подключаются по-разному, поэтому сравниваем безразмерные доли.
    # Источник: готовые расчёты смен (shift_results: доступность, производительность, качество, OEE) и shifts
    # (изделие, гнёзда, идеальный цикл), средние по сменам с данными; способ подключения хранится в machines.interface.
    mc = fleet_mod.machine_comparison(cached_fleet(ds_id, store.dataset_version(ds_id)), data, store.list_machines())
    if mc is not None and len(mc) > 1:
        with box("machines_cmp"):
            head("Сравнение станков",
                 "Станки делают разные изделия и подключены по-разному, поэтому сравниваются доли: доступность, "
                 "производительность, качество и OEE (среднее по сменам, где была связь).")
            show = mc.copy()
            for col in ("Доступность", "Производительность", "Качество", "OEE"):
                show[col] = show[col].map(lambda v: "нет данных" if v is None or v != v else fmt_pct(v))
            st.dataframe(show, hide_index=True)
            no_data = [str(m) for m in mc.loc[mc["OEE"].isna(), "Станок"]]
            if no_data:
                st.caption("Нет смен с полной связью по станкам: " + ", ".join(no_data)
                           + ". Доступность, производительность и OEE по ним не считаются.")
            chart(machine_compare_chart(mc, theme=THEME), key="cmp_machines")
    rows = []
    for m, s_id in pairs:
        try:
            r = compute_shift_oee(data, m, s_id)
        except DataLoadError:
            continue
        cp = plan_completion(r)
        rows.append({"label": f"{s_id} · {m}", "oee": r.oee, "Смена": s_id, "Станок": m, "Изделие": r.product,
                     "План, шт": fmt_int(r.target_good), "Годных, шт": fmt_int(r.good),
                     "План выполнен": fmt_pct(cp), "OEE": fmt_pct(r.oee) if r.is_complete else "нет данных",
                     "Простои, мин": fmt_int(r.stop_min + r.unknown_min)})
    if len(rows) > 1:
        with box("compare"):
            head("Сравнение смен и станков")
            cmp_df = pd.DataFrame(rows)
            st.dataframe(cmp_df.drop(columns=["label", "oee"]), hide_index=True)
            if cmp_df["oee"].notna().any():
                chart(oee_compare_chart(cmp_df, theme=THEME), key="cmp_oee")

    with box("download"):
        head("Скачать отчёт")
        d1, d2 = st.columns(2)
        d1.download_button("Отчёт (HTML, можно печатать в PDF)", icon=":material/download:",
                           data=i18n.tr(build_report_html(res, resolved, reasons, start_label)).encode("utf-8"),
                           file_name=f"otchet_{machine}_{shift}.html", mime="text/html")
        d2.download_button("Остановки (CSV для Excel)", icon=":material/download:",
                           data=stops_export(resolved).to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"ostanovki_{machine}_{shift}.csv", mime="text/csv")


# ================================================================== вкладка: прогноз
def tab_forecast() -> None:
    head("Прогноз потерь и рекомендации",
         "Сколько изделий и денег станки теряют относительно идеальной работы, если каждая смена будет такой же, как в данных.")
    in_data = set(data["shifts"]["machine_id"])
    mach = store.list_machines()
    mach = mach[mach["machine_id"].isin(in_data)]
    editable = can(user, "manage_machines")
    with box("assump"):
        head("Настройки станков",
             "У каждого станка своя цена изделия и режим работы: потери считаются по настройкам именно этого станка. "
             "В выданных файлах цены нет, поэтому значение по умолчанию — пример.")
        with st.form("machines_form"):
            vals = {}
            for r in mach.itertuples():
                c0, c1, c2, c3, c4 = st.columns([2, 2, 2, 2, 2])
                prod = f" · {r.product}" if r.product else ""
                c0.markdown(f"**{r.machine_id}**{prod}" + ("" if not r.is_default else "<br><span class='hint'>цена по умолчанию (пример)</span>"),
                            unsafe_allow_html=True)
                price = c1.number_input("Цена изделия, тг", min_value=0.0, value=float(r.unit_price), step=50.0,
                                        key=f"mp_{r.machine_id}", disabled=not editable)
                spd = c2.number_input("Смен в сутки", min_value=1.0, max_value=4.0, value=float(r.shifts_per_day),
                                      step=1.0, key=f"ms_{r.machine_id}", disabled=not editable)
                dpw = c3.number_input("Рабочих дней в неделю", min_value=1.0, max_value=7.0,
                                      value=float(r.days_per_week), step=1.0, key=f"md_{r.machine_id}",
                                      disabled=not editable)
                known = ["не указано", "OPC UA", "EUROMAP 77", "Modbus TCP", "Файлы CSV", "Другое"]
                cur = r.interface if r.interface in known else ("Другое" if r.interface else "не указано")
                link = c4.selectbox("Подключение", known, index=known.index(cur), key=f"mi_{r.machine_id}",
                                    disabled=not editable, help="Как станок передаёт данные в систему.")
                vals[r.machine_id] = (price, spd, dpw, "" if link == "не указано" else link)
            if editable:
                if st.form_submit_button("Сохранить настройки", icon=":material/save:"):
                    try:
                        for m, (p_, s_, d_, i_) in vals.items():
                            store.save_machine(m, p_, s_, d_, by=user["username"], interface=i_)
                        log_action(user, "machine_saved", details={"info": ", ".join(vals)})
                    except store.StoreError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["flash"] = "Настройки станков сохранены."
                        st.rerun()
            else:
                st.form_submit_button("Сохранить настройки", disabled=True)
                st.caption("Менять цену и режим работы станков могут руководитель и администратор.")

    fl = fleet_mod.fleet_summary(cached_fleet(ds_id, store.dataset_version(ds_id)), store.list_machines())
    if fl is not None:
        tot_fl = fl[fl["Станок"] == "Всего"].iloc[0]
        with box("fleet"):
            head("Все станки набора", "Среднее по сменам с данными, деньги по цене и режиму работы каждого станка.")
            k = st.columns(4)
# Сводка по всем станкам набора считается в fleet.fleet_summary(): для каждой смены потери в штуках
# (остановки, замедление, брак) берутся из расчёта OEE, усредняются по сменам с данными и умножаются
# на цену изделия и режим работы КОНКРЕТНОГО станка (таблица machines: unit_price, shifts_per_day, days_per_week).
# Неделя = смена * смен в сутки * дней в неделю; месяц = неделя * 52/12; год = неделя * 52.
            card(k[0], "Потери за неделю", fmt_money(tot_fl["Неделя"]), sub=f"станков: {len(fl) - 1}", icon="coins")
            card(k[1], "За месяц", fmt_money(tot_fl["Месяц"]), icon="coins")
            card(k[2], "За год", fmt_money(tot_fl["Год"]), tone="bad", icon="coins")
            card(k[3], "Смен в расчёте", fmt_int(tot_fl["Смен в данных"] - tot_fl["Смен без связи"]),
                 sub=f"без связи: {fmt_int(tot_fl['Смен без связи'])}", icon="clock")
            f1, f2 = st.columns([3, 2])
            with f1:
                show = fl.copy()
                show["OEE средний"] = show["OEE средний"].map(lambda v: "—" if pd.isna(v) else fmt_pct(v))
                show["Потери за смену, шт"] = show["Потери за смену, шт"].map(fmt_int)
                show["Цена изделия, тг"] = show["Цена изделия, тг"].map(lambda v: "—" if pd.isna(v) else fmt_int(v))
                for name in ("Неделя", "Месяц", "Год"):
                    show[name] = show[name].map(fmt_money)
                st.dataframe(show[["Станок", "Изделие", "Смен в данных", "OEE средний", "Потери за смену, шт",
                                   "Цена изделия, тг", "Неделя", "Месяц", "Год"]], hide_index=True)
            with f2:
                chart(fleet_chart(fl, "Год", theme=THEME), key="fleet_chart")
            if not bool(tot_fl["Цена задана"]):
                st.caption("У части станков цена по умолчанию (500 тг): руководитель может указать настоящую выше.")

    head(f"Выбранная смена: {shift} · {machine}",
         f"Цена изделия {fmt_int(assumptions.unit_cost)} тг, смен в сутки {fmt_int(assumptions.shifts_per_day)}, "
         f"рабочих дней в неделю {fmt_int(assumptions.days_per_week)} (настройки этого станка).")
    tbl = money_table(res, assumptions)
    if tbl is None:
        st.warning("Связь со станком пропадала, поэтому потери посчитать нельзя.")
        return
    tot = tbl[tbl["Источник"] == "Всего"].iloc[0]
    k = st.columns(4)
# Потери за смену в деньгах (forecast.money_table): штуки потерь (остановки, замедление, брак; их даёт OEE)
# * machines.unit_price выбранного станка. Недели/месяцы/годы получаются умножением на его режим работы.
    card(k[0], "Потери за смену", fmt_money(tot["Смена"]), sub=f"{fmt_int(tot['Изделий за смену'])} шт относительно идеала",
         tone="bad", icon="coins")
    card(k[1], "За неделю", fmt_money(tot["Неделя"]), icon="coins")
    card(k[2], "За месяц", fmt_money(tot["Месяц"]), icon="coins")
    card(k[3], "За год", fmt_money(tot["Год"]), tone="bad", icon="coins")
    with box("money_tbl"):
        head("Откуда потери", "Деньги по каждому источнику и периоду. Остановки, замедление и брак в сумме дают потерю до идеала.")
        c1, c2 = st.columns([2, 3])
        with c1:
            show = tbl.copy()
            show["Изделий за смену"] = show["Изделий за смену"].map(fmt_int)
            for name, _ in PERIODS:
                show[name] = show[name].map(fmt_money)
            st.dataframe(show, hide_index=True)
        with c2:
            chart(money_chart(tbl, "Год", theme=THEME), key="fc_chart")
    with box("brak_cost"):
        head("Сколько стоит брак", "Передвиньте ползунок: какая доля изделий уходит в брак.")
        share = st.slider("Доля брака, %", 0.0, 20.0, 7.0, 0.5, key="fc_defect") / 100
        w = defect_what_if(res, share, assumptions)
        k = st.columns(4)
        card(k[0], "Брак за смену", f"{fmt_int(w['scrap_shift'])} шт", sub=f"при выпуске {fmt_int(res.produced)} шт", icon="x")
        card(k[1], "За неделю", fmt_money(w["week"]), icon="coins")
        card(k[2], "За месяц", fmt_money(w["month"]), icon="coins")
        card(k[3], "За год", fmt_money(w["year"]), tone="bad", icon="coins")
    with box("scenario"):
        head("Что даст улучшение", "Сколько вернёт сокращение потерь. Оценка по этой смене, не обещание.")
        s1, s2, s3 = st.columns(3)
        cut_stops = s1.slider("Сократить остановки, %", 0, 100, 25, 5, key="fc_cs") / 100
        cut_speed = s2.slider("Убрать замедления, %", 0, 100, 50, 5, key="fc_csp") / 100
        cur = (res.rejected / res.produced) if res.produced else 0.0
        target_def = s3.slider("Брак снизить до, %", 0.0, 20.0, round(cur * 50, 1), 0.5, key="fc_td") / 100
        sc = scenario(res, assumptions, cut_stops, cut_speed, target_def)
        k = st.columns(3)
        card(k[0], "Вернёт за смену", f"{fmt_int(sc['pieces_shift'])} шт", icon="package", tone="good")
        card(k[1], "Экономия в месяц", fmt_money(sc["month"]), icon="coins", tone="good")
        card(k[2], "Экономия в год", fmt_money(sc["year"]), icon="coins", tone="good")
    with box("recs"):
        head("Рекомендации", "По цифрам этой смены, от самой выгодной меры к менее выгодной.")
        if not recs:
            st.success("Явных потерь нет, рекомендаций не нужно.")
        for r in recs:
            st.markdown(banner("warn" if r.pieces_per_shift else "", r.title, r.text), unsafe_allow_html=True)
    st.caption("Расчёт «если каждая смена будет такой же» — прикидка, а не прогноз выпуска: реальные потери зависят "
               "от заказов, сырья и износа. Причины брака в данных отсутствуют, поэтому мы не называем их.")


# ================================================================== вкладка: помощник
def tab_assistant() -> None:
    head("Помощник по смене", f"Отвечает простым языком по цифрам смены {shift} · {machine}. "
                              "Без ключа ИИ работает на расчётах приложения, ничего не выдумывает.")
    key = f"chat_{machine}_{shift}"
    hist = st.session_state.setdefault(key, [])
    pending = None
    with box("chat_sugg"):
        st.caption("Частые вопросы")
        cols = st.columns(3)
        for i, q in enumerate(SUGGESTIONS):
            if cols[i % 3].button(q, key=f"sg_{i}", icon=":material/chat_bubble:"):
                pending = q
    typed = st.chat_input("Спросите о смене: например, «сколько стоял станок?»")
    pending = typed or pending
    if pending:
        text, src = answer(pending, facts, use_llm=(mode_override == "openai") if mode_override else None)
        hist.append({"q": pending, "a": text, "src": src})
    with box("chat_log"):
        if not hist:
            st.caption("Здесь появятся вопросы и ответы. Выберите подсказку выше или напишите свой вопрос.")
        for m in reversed(hist):
            with st.chat_message("user"):
                st.markdown(md_escape(m["q"]))
            with st.chat_message("assistant"):
                st.markdown(m["a"])
                st.caption("Ответ языковой модели по данным смены" if m["src"] == "llm" else "Ответ по расчётам смены")
        if hist and st.button("Очистить переписку", key="chat_clear"):
            st.session_state[key] = []
            st.rerun()


# ================================================================== вкладка: журнал правок
def tab_audit() -> None:
    head("Журнал правок")
    st.caption("Кто и когда записал или изменил причину остановки. Записи нельзя удалить из приложения.")
    c1, c2 = st.columns(2)
    only_shift = c1.checkbox("Только выбранная смена", value=True)
    show_login = c2.checkbox("Показывать входы в систему", value=False)
    df = list_audit(shift if only_shift else None)
    if not show_login and not df.empty:
        df = df[~df["Действие"].isin(["Вход в систему", "Выход", "Регистрация"])]
    if df.empty:
        st.info("Записей пока нет. Они появятся, когда сотрудники начнут вносить причины остановок.")
    else:
        st.dataframe(df, hide_index=True)
        st.download_button("Скачать журнал (CSV)", icon=":material/download:",
                           data=df.to_csv(index=False).encode("utf-8-sig"), file_name="zhurnal_pravok.csv",
                           mime="text/csv")
    # Журнал расхождений: остановки, где станок и мастер противоречат друг другу, причина нигде не названа или мастер
    # исправил подсказку ИИ. Строится из остановок (hist_states/messages/notes) и выбора человека (decisions: кто и когда).
    with box("conflicts"):
        head("Расхождения станка и мастера",
             "Здесь собраны остановки, где записи станка и мастера противоречат друг другу, причина нигде не названа "
             "или мастер исправил подсказку ИИ. «Открыто» — причину ещё никто не подтвердил, «Решено» — видно, кто и когда.")
        cdf = conflict_log(data, ds_id, mode=mode_override, machine=machine if only_shift else None,
                           shift=shift if only_shift else None)
        if cdf.empty:
            st.info("Расхождений нет.")
        else:
            n_open = int((cdf["Статус"] == "Открыто").sum())
            k = st.columns(2)
            card(k[0], "Открытых расхождений", fmt_int(n_open), tone="bad" if n_open else "good", icon="alert")
            card(k[1], "Решено", fmt_int(len(cdf) - n_open), icon="check")
            st.dataframe(cdf, hide_index=True)
            st.download_button("Скачать расхождения (CSV)", icon=":material/download:",
                               data=cdf.to_csv(index=False).encode("utf-8-sig"), file_name="rashozhdeniya.csv",
                               mime="text/csv", key="dl_conflicts")


# ================================================================== вкладка: пользователи
def tab_users() -> None:
    head("Пользователи и роли")
    users = list_users()
    st.dataframe(pd.DataFrame({
        "Логин": [u["username"] for u in users], "Сотрудник": [u["full_name"] for u in users],
        "Роль": [ROLES[u["role"]] for u in users], "Должность": [u["position"] for u in users],
        "Создан": [u["created"].replace("T", " ")[:16] for u in users]}), hide_index=True)
    st.markdown("**Права ролей**")
    st.dataframe(pd.DataFrame([
        ("Смотреть смену и онлайн-режим", "да", "да", "да", "да"),
        ("Записывать причину остановки", "да", "да", "нет", "нет"),
        ("Принять все предложения ИИ", "нет", "да", "нет", "нет"),
        ("Отчёты и сравнение смен", "нет", "да", "да", "да"),
        ("Журнал правок", "нет", "да", "да", "да"),
        ("Загрузка истории станков (CSV)", "нет", "да", "да", "да"),
        ("Сброс причин смены", "нет", "да", "нет", "да"),
        ("Цена изделия и режим работы станков", "нет", "нет", "да", "да"),
        ("Расписание смен", "нет", "нет", "да", "да"),
        ("Пользователи и роли", "нет", "нет", "нет", "да"),
    ], columns=["Действие", "Оператор", "Мастер смены", "Руководитель", "Администратор"]), hide_index=True)

    st.markdown("**Создать пользователя**")
    with st.form("new_user"):
        a, b = st.columns(2)
        full = a.text_input("Фамилия и имя")
        login = b.text_input("Логин")
        c, d = st.columns(2)
        role = c.selectbox("Роль", list(ROLES), index=0, format_func=lambda r: ROLES[r])
        pw = d.text_input("Пароль (от 6 символов)", type="password")
        if st.form_submit_button("Создать"):
            try:
                created = create_user(login, full, pw, role=role)
            except AuthError as exc:
                st.error(str(exc))
            else:
                log_action(user, "user_created", details={"target": created["username"], "role": ROLES[role]})
                st.success(f"Пользователь {created['username']} создан.")
                st.rerun()

    st.markdown("**Изменить роль или пароль**")
    with st.form("edit_user"):
        who = st.selectbox("Пользователь", [u["username"] for u in users])
        a, b = st.columns(2)
        new_role = a.selectbox("Новая роль", ["не менять"] + list(ROLES),
                               format_func=lambda r: r if r == "не менять" else ROLES[r])
        new_pw = b.text_input("Новый пароль (необязательно)", type="password")
        if st.form_submit_button("Применить"):
            try:
                if new_role != "не менять":
                    set_role(who, new_role)
                    log_action(user, "role_changed", details={"target": who, "role": ROLES[new_role]})
                if new_pw:
                    reset_password(who, new_pw)
                    log_action(user, "password_reset", details={"target": who})
            except AuthError as exc:
                st.error(str(exc))
            else:
                st.success("Изменения сохранены.")


# ================================================================== вкладка: расчёт
def tab_calc() -> None:
    head("Как посчитан OEE")
    st.caption("Все числа можно проверить вручную.")
    ipp = res.ideal_s_per_piece
    src = pd.DataFrame([
        ("Плановое время", f"{res.planned_min:.0f}", "мин", "shifts.csv: planned_seconds ÷ 60 (перерыв уже вычтен)"),
        ("Остановки (STOP)", f"{res.stop_min:.0f}", "мин", "states.csv: сумма интервалов STOP"),
        ("Нет связи (NO_SIGNAL)", f"{res.unknown_min:.0f}", "мин", "states.csv"),
        ("Время работы", f"{res.run_min:.0f}", "мин", "плановое время − остановки − нет связи"),
        ("Идеальный цикл", f"{res.ideal_cycle_s:g}", "с", "shifts.csv: ideal_cycle_s"),
        ("Активных гнёзд", f"{res.cavities}", "шт", "shifts.csv: active_cavities"),
        ("Идеальное время на 1 изделие", f"{ipp:g}", "с", "идеальный цикл ÷ гнёзда"),
        ("Выпущено всего", fmt_int(res.produced), "шт", "quality.csv: produced"),
        ("Брак", fmt_int(res.rejected), "шт", "quality.csv: rejected"),
        ("Годные", fmt_int(res.good), "шт", "выпущено − брак"),
        ("План годных", fmt_int(res.target_good), "шт", "shifts.csv: target_good"),
        ("Теоретический максимум", fmt_int(res.theoretical_max), "шт", "плановое время ÷ идеальное время на изделие"),
    ], columns=["Величина", "Значение", "Ед.", "Откуда"])
    st.dataframe(src, hide_index=True)

    if res.is_complete:
        run_s = res.run_min * 60
        ideal_s = res.produced * ipp
        st.markdown(f"""
**Доступность** = время работы ÷ плановое время = {res.run_min:.0f} ÷ {res.planned_min:.0f} = **{fmt_pct(res.availability, 2)}**

**Производительность** = идеальное время на выпуск ÷ фактическое время работы
= {fmt_int(res.produced)} × {ipp:g} с ÷ {fmt_int(run_s)} с = {fmt_int(ideal_s)} ÷ {fmt_int(run_s)} = **{fmt_pct(res.performance, 2)}**

**Качество** = годные ÷ выпущено = {fmt_int(res.good)} ÷ {fmt_int(res.produced)} = **{fmt_pct(res.quality, 2)}**

**OEE** = {fmt_pct(res.availability, 2)} × {fmt_pct(res.performance, 2)} × {fmt_pct(res.quality, 2)} = **{fmt_pct(res.oee, 2)}**
""")
        st.caption("Проверка другим путём: годные × время на изделие ÷ плановое время = "
                   f"{fmt_int(res.good)} × {ipp:g} ÷ {fmt_int(res.planned_min * 60)} = {fmt_pct(res.good * ipp / (res.planned_min * 60), 2)}.")
    else:
        st.warning("При потере связи часть смены неизвестна, поэтому доступность, производительность и OEE "
                   "не рассчитываются. Известные величины показаны в таблице выше.")

    notes_all = list(data.warnings) + list(res.notes)
    if notes_all:
        with st.expander("Примечания к данным"):
            for n in notes_all:
                st.write("• " + n)


# ================================================================== вкладка: личный кабинет
def tab_profile() -> None:
    prof = auth_mod.get_profile(user["username"]) or {}
    act = auth_mod.user_activity(user["username"])
    nxt = sched.next_shift(user["username"])

    with box("profile_head"):
        if prof.get("avatar"):
            av = f"<img src='data:image/jpeg;base64,{base64.b64encode(prof['avatar']).decode()}' alt=''>"
        else:
            ini = "".join(p[0] for p in user["full_name"].split()[:2]).upper() or "?"
            av = f"<div class='avatar'>{ini}</div>"
        st.markdown(
            f"<div class='pf-row'>{av}<div><div class='pf-name'>{user['full_name']}</div>"
            f"<div class='pf-sub'>{role_title(user)} · логин {user['username']}</div>"
            f"<div class='pf-sub'>Телефон: {prof.get('phone') or 'не указан'}</div></div></div>",
            unsafe_allow_html=True)

    cols = st.columns(3)
    with cols[0]:
        card(st, "Записей причин", fmt_int(act["total"]), "за всё время", icon="check")
    with cols[1]:
        card(st, "За 7 дней", fmt_int(act["week"]), "записей причин остановок", icon="clock")
    with cols[2]:
        if nxt:
            when = "сегодня" if nxt["is_today"] else nxt["date"].strftime("%d.%m")
            card(st, "Ближайшая смена", f"{when}", f"{nxt['name']} · {nxt['time']} · {nxt['machine_id']}", icon="calendar")
        else:
            card(st, "Ближайшая смена", "нет", "расписание пока не задано", icon="calendar")

    with box("profile_schedule"):
        head("Моё расписание", "Рабочие смены на неделю или месяц. Расписание составляет руководитель.")
        mode = st.radio("Период", ["Неделя", "Месяц"], horizontal=True, label_visibility="collapsed", key="pf_mode")
        today = datetime.now().date()
        if mode == "Неделя":
            off = st.session_state.setdefault("pf_week", 0)
            b1, b2, b3 = st.columns([1, 1, 4])
            if b1.button("Назад", key="pf_wp", icon=":material/chevron_left:"):
                st.session_state["pf_week"] -= 1
                st.rerun()
            if b2.button("Вперёд", key="pf_wn", icon=":material/chevron_right:"):
                st.session_state["pf_week"] += 1
                st.rerun()
            ws = sched.week_start(today) + timedelta(days=7 * off)
            b3.markdown(f"**{ws.strftime('%d.%m')} — {(ws + timedelta(days=6)).strftime('%d.%m.%Y')}**")
            tbl = sched.my_schedule(user["username"], ws, ws + timedelta(days=6))
            if tbl.empty:
                st.info("На этой неделе смен нет.")
            else:
                st.dataframe(tbl, hide_index=True, use_container_width=True)
        else:
            m = st.session_state.setdefault("pf_month", today.year * 12 + today.month - 1)
            b1, b2, b3 = st.columns([1, 1, 4])
            if b1.button("Назад", key="pf_mp", icon=":material/chevron_left:"):
                st.session_state["pf_month"] -= 1
                st.rerun()
            if b2.button("Вперёд", key="pf_mn", icon=":material/chevron_right:"):
                st.session_state["pf_month"] += 1
                st.rerun()
            y, mo = divmod(m, 12)
            b3.markdown(f"**{sched.MONTHS[mo + 1]} {y}**")
            st.markdown(sched.month_calendar_html(user["username"], y, mo + 1, today), unsafe_allow_html=True)
            st.caption("Смена 1 — 08:00–16:00, смена 2 — 16:00–00:00, смена 3 — 00:00–08:00.")

    left, right = st.columns(2)
    with left:
        with box("profile_data"):
            head("Данные профиля", "Фото и номер телефона видны руководителю.")
            with st.form("pf_form"):
                phone = st.text_input("Номер телефона", value=prof.get("phone", ""), placeholder="+7 701 123 45 67")
                photo = st.file_uploader("Фото (JPG или PNG, до 3 МБ)", type=["jpg", "jpeg", "png"])
                drop = st.checkbox("Удалить текущее фото", value=False)
                if st.form_submit_button("Сохранить", icon=":material/save:"):
                    try:
                        auth_mod.update_profile(user["username"], phone=phone,
                                                avatar=photo.getvalue() if photo else None,
                                                clear_avatar=drop and not photo)
                    except AuthError as exc:
                        st.error(str(exc))
                    else:
                        log_action(user, "profile_updated", details={"info": "телефон или фото"})
                        st.success("Профиль сохранён.")
                        st.rerun()
    with right:
        with box("profile_pass"):
            head("Смена пароля", "Пароль не короче 6 символов.")
            with st.form("pw_form", clear_on_submit=True):
                old = st.text_input("Текущий пароль", type="password")
                n1 = st.text_input("Новый пароль", type="password")
                n2 = st.text_input("Повторите новый пароль", type="password")
                if st.form_submit_button("Сменить пароль", icon=":material/lock:"):
                    try:
                        auth_mod.change_password(user["username"], old, n1, n2)
                    except (AuthError, ValueError) as exc:
                        st.error(str(exc))
                    else:
                        log_action(user, "password_changed")
                        st.success("Пароль изменён.")

    with box("profile_records"):
        head("Мои записи", "Последние причины остановок, которые вы внесли.")
        rec = act["recent"]
        if len(rec):
            st.dataframe(rec[["Время", "Действие", "Смена", "Остановка", "Подробности"]], hide_index=True,
                         use_container_width=True)
        else:
            st.info("Вы пока не записывали причин остановок.")


# ================================================================== вкладка: смены (назначение работников)
def tab_schedule() -> None:
    head("Смены", "Назначьте сотрудников на смены и станки. Каждый увидит это в своём личном кабинете.")
    today = datetime.now().date()
    off = st.session_state.setdefault("sc_week", 0)
    b1, b2, b3 = st.columns([1, 1, 4])
    if b1.button("Назад", key="sc_p", icon=":material/chevron_left:"):
        st.session_state["sc_week"] -= 1
        st.rerun()
    if b2.button("Вперёд", key="sc_n", icon=":material/chevron_right:"):
        st.session_state["sc_week"] += 1
        st.rerun()
    ws = sched.week_start(today) + timedelta(days=7 * off)
    b3.markdown(f"**Неделя {ws.strftime('%d.%m')} — {(ws + timedelta(days=6)).strftime('%d.%m.%Y')}**")
    staff = [u for u in list_users() if u["role"] in ("operator", "master")]

    with box("sched_grid"):
        head("Кто и когда работает", "В ячейке: номер смены и станок. Прочерк — выходной.")
        st.dataframe(sched.week_grid(ws, staff), hide_index=True, use_container_width=True)
    with box("sched_cover"):
        head("Сколько людей на сменах", "Нули — смены без людей, их стоит закрыть.")
        st.dataframe(sched.coverage(ws), hide_index=True, use_container_width=True)

    left, right = st.columns(2)
    with left:
        with box("sched_assign"):
            head("Назначить на смену", "Можно выбрать несколько сотрудников и период. Прежнее назначение на эти дни заменится.")
            with st.form("sc_assign"):
                who = st.multiselect("Сотрудники", [u["username"] for u in staff],
                                     format_func=lambda x: next(short_name(u["full_name"]) for u in staff if u["username"] == x))
                period = st.date_input("Даты (с … по …)", value=(ws, ws), format="DD.MM.YYYY")
                c1, c2 = st.columns(2)
                shift_no = c1.selectbox("Смена", list(sched.SHIFTS),
                                        format_func=lambda n: f"{sched.SHIFTS[n]['name']} ({sched.SHIFTS[n]['time']})")
                machine = c2.selectbox("Станок", sched.MACHINES)
                if st.form_submit_button("Назначить", icon=":material/event_available:"):
                    d1, d2 = (period[0], period[-1]) if isinstance(period, (list, tuple)) and period else (ws, ws)
                    try:
                        n = sched.assign(who, d1, d2, shift_no, machine, by=user)
                    except sched.ScheduleError as exc:
                        st.error(str(exc))
                    else:
                        st.success(f"Назначено: {n} записей.")
                        st.rerun()
    with right:
        with box("sched_remove"):
            head("Снять со смены", "Выходной ставится удалением назначения.")
            with st.form("sc_remove"):
                who1 = st.selectbox("Сотрудник", [u["username"] for u in staff],
                                    format_func=lambda x: next(short_name(u["full_name"]) for u in staff if u["username"] == x))
                period1 = st.date_input("Даты (с … по …)", value=(ws, ws), format="DD.MM.YYYY", key="sc_rm_dates")
                if st.form_submit_button("Снять", icon=":material/event_busy:"):
                    d1, d2 = (period1[0], period1[-1]) if isinstance(period1, (list, tuple)) and period1 else (ws, ws)
                    n = sched.unassign(who1, d1, d2, by=user)
                    st.success(f"Снято назначений: {n}.") if n else st.info("В эти дни назначений не было.")
                    if n:
                        st.rerun()


# ================================================================== вкладка: данные (история станков)
def sample_zip() -> bytes:
    """Пример файлов (базовая смена S01) одним архивом, чтобы было видно нужный формат."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted((DATA_DIR / "basic").glob("*.csv")):
            z.write(p, p.name)
    return buf.getvalue()


def tab_data() -> None:
    head("Данные", "История станков хранится в базе данных. Загрузите файлы новых смен: они считаются теми же "
                   "формулами, что и базовая смена.")
    # Расчёт смен выполняется один раз при загрузке и хранится в таблице shift_results; старые данные чистятся раз в месяц.
    months = store.retention_months()
    if months:
        lp = store.last_purge()
        st.caption("Результаты расчёта смен хранятся в базе и не пересчитываются при каждом открытии. "
                   f"Загруженная история старше {months} мес. удаляется автоматически раз в месяц "
                   "(встроенные наборы не трогаются). Последняя очистка: "
                   f"{fmt_dt(datetime.fromisoformat(lp)) if lp else 'ещё не было'}.")
    else:
        st.caption("Автоудаление старых данных выключено.")
    report = st.session_state.get("upload_report")
    if report:
        st.success(f"Загружено: {report['shifts_added']} смен. Всего в наборе «{report['title']}»: "
                   f"{report['shifts_total']}. Станки: {', '.join(report['machines'])}.")
        for w in report["warnings"]:
            st.warning(w)

    with box("data_list"):
        head("Наборы данных", "Выбрать набор можно вверху страницы. Набор — это любое количество смен и станков.")
        show = dsets.rename(columns={"title": "Название", "shifts": "Смен", "machines": "Станки",
                                     "date_from": "С", "date_to": "По", "uploaded_by": "Загрузил",
                                     "updated_ts": "Обновлён"})
        show["Обновлён"] = show["Обновлён"].map(lambda t: str(t).replace("T", " ")[:16])
        show["Загрузил"] = show["Загрузил"].replace({"system": "встроенный", "": "—"})
        st.dataframe(show[["Название", "Смен", "Станки", "С", "По", "Загрузил", "Обновлён"]], hide_index=True)

    if can(user, "upload_data"):
        with box("data_upload"):
            head("Загрузить файлы смен",
                 "Выберите сразу все CSV: shifts и states обязательны, остальные (messages, notes, quality, cycles, "
                 "planned_breaks) желательны. Формат как в выданных файлах: UTF-8, запятая, время с поясом +05:00. "
                 "Смены с теми же станком и номером смены обновляются, дубликатов не будет.")
            files = st.file_uploader("Файлы смен (CSV)", type="csv", accept_multiple_files=True, key="dt_files")
            modes = ["Новый набор данных", "Добавить смены к набору"]
            replaceable = [i for i, b in zip(dsets["id"], dsets["builtin"]) if not b]
            if replaceable:
                modes.append("Заменить набор целиком")
            mode = st.radio("Куда сохранить", modes, key="dt_mode", horizontal=True)
            title, target = "", ""
            if mode == modes[0]:
                title = st.text_input("Название набора", key="dt_title", placeholder="Например: ТПА-01 и ТПА-02, декабрь")
            elif mode == modes[1]:
                target = st.selectbox("К какому набору добавить", list(ds_titles), format_func=lambda i: ds_titles[i],
                                      key="dt_target", index=list(ds_titles).index(ds_id))
            else:
                target = st.selectbox("Какой набор заменить", replaceable, format_func=lambda i: ds_titles[i],
                                      key="dt_target_r")
                st.caption("Прежние смены этого набора будут удалены, причины остановок по ним тоже.")
            if st.button("Проверить и загрузить", type="primary", icon=":material/upload:", disabled=not files):
                try:
                    if mode == modes[0]:
                        if len(title.strip()) < 3:
                            raise store.StoreError("Введите название набора (не короче 3 символов).")
                        new_id, n = store.slugify(title), 2
                        while new_id in ds_titles:
                            new_id, n = f"{store.slugify(title)}-{n}", n + 1
                        info = store.import_uploads({f.name: f.getvalue() for f in files}, new_id, title.strip(),
                                                    by=user["username"], mode="replace")
                        info["title"] = title.strip()
                    else:
                        info = store.import_uploads({f.name: f.getvalue() for f in files}, target, ds_titles[target],
                                                    by=user["username"],
                                                    mode="append" if mode == modes[1] else "replace")
                        info["title"] = ds_titles[target]
                except (DataLoadError, store.StoreError) as exc:
                    st.error(str(exc))
                except Exception as exc:  # noqa: BLE001 — любой сбой разбора не должен ронять приложение
                    st.error(f"Не удалось загрузить файлы: {exc}")
                else:
                    log_action(user, "data_uploaded", details={"info": f"{info['title']}: +{info['shifts_added']} смен"})
                    st.session_state["upload_report"] = info
                    st.session_state["ds_pending"] = info["dataset_id"]
                    st.session_state["flash"] = f"Загружено смен: {info['shifts_added']}"
                    cached_load.clear()
                    cached_fleet.clear()
                    st.rerun()
            st.download_button("Скачать пример файлов (смена S01)", data=sample_zip(), file_name="primer_smeny_S01.zip",
                               mime="application/zip", icon=":material/download:")
            st.caption("После загрузки откроется новый набор. Цену изделия для новых станков укажите во вкладке «Прогноз».")

    if can(user, "delete_dataset") and (~dsets["builtin"].astype(bool)).any():
        with box("data_delete"):
            head("Удалить набор данных", "Встроенные наборы удалить нельзя. Удаляются и причины остановок по этим сменам.")
            own = [i for i, b in zip(dsets["id"], dsets["builtin"]) if not b]
            victim = st.selectbox("Набор", own, format_func=lambda i: ds_titles[i], key="dt_del")
            sure = st.checkbox("Понимаю, что это нельзя отменить", key="dt_del_ok")
            if st.button("Удалить набор", icon=":material/delete:", disabled=not sure):
                title_v = ds_titles[victim]
                store.delete_dataset(victim)
                log_action(user, "dataset_deleted", details={"info": title_v})
                cached_load.clear()
                cached_fleet.clear()
                st.session_state["flash"] = "Набор данных удалён."
                st.rerun()


RENDER = {"main": tab_main, "live": tab_live, "report": tab_report, "audit": tab_audit,
          "calc": tab_calc, "users": tab_users, "forecast": tab_forecast, "assistant": tab_assistant,
          "profile": tab_profile, "schedule": tab_schedule, "data": tab_data}
TITLES = {"main": "Смена", "live": "Онлайн", "report": "Отчёт", "audit": "Журнал правок",
          "calc": "Расчёт OEE", "users": "Пользователи", "forecast": "Прогноз", "assistant": "Помощник",
          "profile": "Кабинет", "schedule": "Смены", "data": "Данные"}
ORDER = {"operator": ["main", "assistant", "live", "profile"],
         "master": ["main", "assistant", "live", "report", "forecast", "data", "audit", "calc", "profile"],
         "manager": ["report", "forecast", "schedule", "data", "main", "assistant", "live", "audit", "calc", "profile"],
         "admin": ["users", "schedule", "data", "main", "assistant", "live", "report", "forecast", "audit", "calc", "profile"]}

keys = ORDER.get(user["role"], ["main"])
for key, tab in zip(keys, st.tabs([TITLES[k] for k in keys])):
    with tab:
        RENDER[key]()
