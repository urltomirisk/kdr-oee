# Схема базы данных

СУБД: SQLite, один файл `app_data/app.db` (путь меняется переменной окружения `KDR_DB_PATH`).
Таблицы создаются кодом при первом запуске: `auth.py` (users, audit), `schedule.py` (assignments),
`store.py` (datasets, machines, decisions, hist_*). Файла базы в репозитории нет: он создаётся сам, встроенные данные
из `data/basic` и `data/unseen` импортируются при первом запуске.

Внешних ключей на уровне SQLite нет (сознательно: загрузка набора идёт одной транзакцией, а связь по паре
`machine_id + shift_id` в файлах заказчика естественная). Связи ниже логические и проверяются кодом при импорте.

## Диаграмма связей

```mermaid
erDiagram
    datasets ||--o{ hist_shifts : "dataset_id"
    datasets ||--o{ decisions : "dataset_id"
    hist_shifts ||--o{ hist_states : "machine_id + shift_id"
    hist_shifts ||--o{ hist_messages : "machine_id + shift_id"
    hist_shifts ||--o{ hist_notes : "machine_id + shift_id"
    hist_shifts ||--o{ hist_cycles : "machine_id + shift_id"
    hist_shifts ||--o{ hist_quality : "machine_id + shift_id"
    hist_shifts ||--o{ hist_planned_breaks : "machine_id + shift_id"
    hist_shifts ||--o| shift_results : "dataset_id + machine_id + shift_id"
    hist_states ||--o| decisions : "stop_id = record_id"
    machines ||--o{ hist_shifts : "machine_id"
    users ||--o{ decisions : "by_user"
    users ||--o{ audit : "username"
    users ||--o{ assignments : "username"
    machines ||--o{ assignments : "machine_id"
```

## Пользователи, журнал, расписание (auth.py, schedule.py)

| Таблица | Поля | Назначение |
|---|---|---|
| `users` | `username` (PK), `full_name`, `position`, `role` (operator / master / manager / admin), `salt`, `pw_hash` (PBKDF2-SHA256), `created`, `phone`, `avatar` (BLOB) | сотрудники и роли |
| `audit` | `id` (PK), `ts`, `username`, `full_name`, `role`, `action`, `shift_id`, `stop_id`, `details` (JSON) | журнал: кто и что изменил |
| `assignments` | `id` (PK), `work_date`, `shift_no` (1–3), `username`, `machine_id`, `created_by`, `created_ts`; `UNIQUE(work_date, username)` | расписание смен |

## Наборы данных и настройки (store.py)

| Таблица | Поля | Назначение |
|---|---|---|
| `datasets` | `id` (PK), `title`, `shifts`, `machines`, `date_from`, `date_to`, `builtin`, `uploaded_by`, `created_ts`, `updated_ts` | реестр наборов истории станков |
| `machines` | `machine_id` (PK), `product`, `unit_price`, `shifts_per_day`, `days_per_week`, `interface`, `updated_by`, `updated_ts` | цена изделия, режим работы и способ подключения (`interface`: OPC UA, EUROMAP 77, Modbus TCP, файлы CSV, другое; по умолчанию «не указано») каждого станка (пусто: значения по умолчанию 500 тг, 3 смены, 7 дней) |
| `decisions` | `dataset_id`, `machine_id`, `shift_id`, `stop_id` (вместе PK), `category`, `ai_category`, `status`, `detail`, `by_user`, `by_name`, `by_role`, `ts` | причина остановки: выбор человека и подсказка ИИ |
| `shift_results` | `dataset_id`, `machine_id`, `shift_id` (вместе PK), `product`, `start`, `oee`, `complete`, `pcs_stops`, `pcs_speed`, `pcs_quality`, `good`, `target`, `availability`, `performance`, `quality_rate`, `computed_ts` | готовый расчёт каждой смены: считается один раз при загрузке, потом только читается; PK не даёт завести дубликат |
| `maintenance` | `key` (PK), `value` | служебные отметки; `last_purge` — когда последний раз работала автоочистка |

## История станков (store.py, данные из CSV)

Каждая таблица `hist_*` повторяет колонки соответствующего CSV плюс первую колонку `dataset_id`.
Время хранится строкой ISO 8601 с поясом `+05:00`.

| Таблица | Колонки | Что хранит |
|---|---|---|
| `hist_shifts` | `machine_id, shift_id, product, start, end, planned_seconds, ideal_cycle_s, active_cavities, target_good` | смена: план, идеальный цикл, число гнёзд, сменное задание |
| `hist_states` | `machine_id, shift_id, record_id, start, end, state` (RUN / STOP / NO_SIGNAL) | состояния станка по интервалам |
| `hist_messages` | `machine_id, shift_id, record_id, time, message` | сообщения контроллера станка |
| `hist_notes` | `machine_id, shift_id, record_id, start, end, comment` | заметки мастера |
| `hist_quality` | `machine_id, shift_id, scope, produced, rejected` | сводка ОТК: выпущено и брак |
| `hist_cycles` | `machine_id, shift_id, cycle_no, end, duration_s, produced` | завершённые циклы |
| `hist_planned_breaks` | `machine_id, shift_id, start, end` | плановые перерывы |

Ключ данных: пара `(machine_id, shift_id)` внутри набора `dataset_id`. Остановка = интервал `STOP` из `hist_states`;
её `record_id` служит `stop_id` в `decisions`. Сообщение и заметка привязываются к остановке по пересечению времени (`stops.py`).

## Расчёт один раз, без дублей, автоочистка

- **Один раз.** При загрузке данных (`store.import_data`) для каждой смены считается OEE и потери, результат пишется в `shift_results`. Сводка по станкам и списки смен читают готовые строки, а не пересчитывают всё при каждом открытии. Экран конкретной смены берёт минутные данные из `hist_*`: ему нужны интервалы, а не итоги.
- **Без дублей.** Ключ `(dataset_id, machine_id, shift_id)` в `shift_results` и `decisions`; при повторной загрузке тех же смен старые строки во всех таблицах удаляются и вставляются заново, при замене набора удаляется весь набор.
- **Автоочистка.** Раз в 30 дней (проверка при запуске и раз в сутки, `store.run_monthly_purge`) удаляются смены загруженных наборов старше срока хранения (по умолчанию 12 месяцев, переменная `KDR_RETENTION_MONTHS`, `0` выключает) вместе с расчётами и причинами, пустые наборы и записи журнала старше срока. Встроенные наборы из `data/` не трогаются. Очистка записывается в журнал действий.

## Откуда берутся метрики

| Метрика | Источник в БД | Формула |
|---|---|---|
| Плановое время | `hist_shifts.planned_seconds` | секунды / 60 (перерыв уже вычтен) |
| Время работы, остановки, нет связи | `hist_states` | сумма интервалов RUN / STOP / NO_SIGNAL |
| Доступность | `hist_states`, `hist_shifts` | время RUN / плановое время |
| Производительность | `hist_quality.produced`, `hist_shifts.ideal_cycle_s`, `active_cavities` | выпущено * (ideal_cycle_s / active_cavities) / время RUN |
| Качество | `hist_quality` | (produced - rejected) / produced |
| OEE | | Доступность * Производительность * Качество (S01: 88,9 % * 90 % * 95 % = 76 %) |
| Недовыпуск | `hist_shifts.target_good`, `hist_quality` | max(0, план - годные) |
| Минуты по причинам | `hist_states`, `decisions` | сумма минут остановок, сгруппированных по `decisions.category` (если выбора нет, берётся подсказка ИИ) |
| Потери в деньгах | `machines`, расчёт OEE | штуки потерь * `unit_price`; неделя = смена * `shifts_per_day` * `days_per_week`; месяц = неделя * 52/12; год = неделя * 52 |
