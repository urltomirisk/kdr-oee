"""Приём данных от станков по сети (HTTP API). Это «середина цепочки» станок → OEE-система → 1С:ERP.

Станок, шлюз сбора данных (OPC UA, EUROMAP 77, MQTT-мост) или любой скрипт отправляет JSON с таблицами смены
в том же составе, что и CSV (shifts, states, messages, notes, quality, cycles, planned_breaks). Данные проходят ту же
проверку, что и загрузка CSV, записываются в базу одной транзакцией, расчёт смены сохраняется в shift_results.
Повторная отправка той же смены заменяет её, дубликатов нет. Новые данные сразу видны в приложении.

Запуск (нужен ключ в окружении):   KDR_INGEST_KEY=секрет python ingest_api.py --port 8502

    GET  /api/v1/health                        проверка связи (без ключа)
    POST /api/v1/ingest                        загрузка смен (заголовок X-API-Key)
    GET  /api/v1/datasets                      список наборов данных
    GET  /api/v1/results?dataset=<id>          готовые результаты по сменам (OEE, потери): для выгрузки в 1С:ERP

Сервер написан на стандартной библиотеке: ничего лишнего ставить не нужно. Для нагрузки заводского масштаба
его заменяют на FastAPI + PostgreSQL, формат запросов остаётся тем же (см. README).
"""
from __future__ import annotations

import argparse
import csv
import hmac
import io
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import auth
import store
from data_loader import SPECS, DataLoadError

log = logging.getLogger("ingest")
MAX_BYTES = 10 * 1024 * 1024               # 10 МБ на запрос
API_USER = {"username": "api", "full_name": "Приём данных по сети", "role": ""}


def _rows_to_csv(rows: list) -> bytes:
    """Список словарей → CSV (UTF-8 с BOM, как в выданных файлах)."""
    cols: list = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def ingest(payload: dict) -> dict:
    """Проверяет и записывает смены. Бросает ValueError / DataLoadError / StoreError с понятным текстом."""
    if not isinstance(payload, dict) or not isinstance(payload.get("tables"), dict):
        raise ValueError("Ожидается JSON вида {\"dataset\": \"...\", \"tables\": {\"shifts\": [...], \"states\": [...]}}.")
    unknown = [t for t in payload["tables"] if t not in SPECS]
    if unknown:
        raise ValueError(f"Неизвестные таблицы: {', '.join(unknown)}. Допустимы: {', '.join(SPECS)}.")
    files = {}
    for name, rows in payload["tables"].items():
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"Таблица «{name}» должна быть списком объектов.")
        files[f"{name}.csv"] = _rows_to_csv(rows)
    title = str(payload.get("title") or payload.get("dataset") or "Данные со станков").strip()
    dataset = store.slugify(str(payload.get("dataset") or title))
    mode = str(payload.get("mode") or "append")
    if mode not in ("append", "replace"):
        raise ValueError("mode: append (добавить смены) или replace (заменить набор).")
    rep = store.import_uploads(files, dataset, title, by="api", mode=mode)
    auth.log_action(API_USER, "data_uploaded", details={"source": "api", "dataset": dataset,
                                                         "shifts": rep["shifts_added"]})
    return {"ok": True, "dataset": dataset, "shifts_added": rep["shifts_added"], "shifts_total": rep["shifts_total"],
            "machines": rep["machines"], "warnings": rep["warnings"]}


def results(dataset: str) -> list:
    """Готовые результаты смен набора в виде списка объектов (для интеграции с 1С:ERP)."""
    df = store.load_results(dataset)
    out = []
    for r in df.itertuples(index=False):
        out.append({"machine_id": r.machine_id, "shift_id": r.shift_id, "product": r.product,
                    "start": r.start.isoformat(), "oee": None if r.oee != r.oee else round(float(r.oee), 6),
                    "complete": bool(r.complete), "good": None if r.good != r.good else float(r.good),
                    "target_good": None if r.target != r.target else float(r.target)})
    return out


def make_handler(api_key: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "KDR-ingest/1.0"

        def log_message(self, fmt, *args):            # тише стандартного журнала
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            given = self.headers.get("X-API-Key", "")
            return bool(api_key) and hmac.compare_digest(given.encode(), api_key.encode())

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if url.path == "/api/v1/health":
                return self._send(200, {"status": "ok"})
            if not self._authorized():
                return self._send(401, {"ok": False, "error": "Неверный или отсутствующий ключ X-API-Key."})
            try:
                if url.path == "/api/v1/datasets":
                    ds = store.list_datasets()
                    return self._send(200, {"datasets": ds[["id", "title", "shifts", "machines", "date_from",
                                                            "date_to"]].to_dict("records")})
                if url.path == "/api/v1/results":
                    ds = (parse_qs(url.query).get("dataset") or [""])[0]
                    if not ds:
                        return self._send(400, {"ok": False, "error": "Укажите ?dataset=<id набора>."})
                    return self._send(200, {"dataset": ds, "shifts": results(ds)})
            except (DataLoadError, store.StoreError) as exc:
                return self._send(404, {"ok": False, "error": str(exc)})
            return self._send(404, {"ok": False, "error": "Нет такого адреса."})

        def do_POST(self):  # noqa: N802
            if urlparse(self.path).path != "/api/v1/ingest":
                return self._send(404, {"ok": False, "error": "Нет такого адреса."})
            if not self._authorized():
                return self._send(401, {"ok": False, "error": "Неверный или отсутствующий ключ X-API-Key."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_BYTES:
                return self._send(413, {"ok": False, "error": f"Размер запроса от 1 байта до {MAX_BYTES // 1048576} МБ."})
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send(400, {"ok": False, "error": "Тело запроса не похоже на JSON."})
            try:
                return self._send(200, ingest(payload))
            except (ValueError, DataLoadError, store.StoreError) as exc:
                return self._send(422, {"ok": False, "error": str(exc)})
            except Exception:  # noqa: BLE001 — не показываем внутренности наружу
                log.exception("Ошибка приёма данных")
                return self._send(500, {"ok": False, "error": "Внутренняя ошибка сервера. Подробности в журнале."})

    return Handler


def serve(host: str, port: int, api_key: str) -> ThreadingHTTPServer:
    store.init_store()
    return ThreadingHTTPServer((host, port), make_handler(api_key))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Приём данных от станков по сети")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8502)
    args = ap.parse_args(argv)
    key = os.getenv("KDR_INGEST_KEY", "")
    if len(key) < 8:
        print("[ОШИБКА] Задайте ключ доступа: переменная KDR_INGEST_KEY (не короче 8 символов).")
        return 1
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    srv = serve(args.host, args.port, key)
    print(f"Приём данных слушает http://{args.host}:{args.port}/api/v1/ (Ctrl+C — остановить)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
