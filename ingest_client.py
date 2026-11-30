"""Отправляет смены из папки с CSV в OEE-систему по сети: имитирует станок или шлюз сбора данных.

    python ingest_client.py --url http://127.0.0.1:8502 --key СЕКРЕТ --folder data/unseen --dataset online
    python ingest_client.py --url https://kdr-oee.duckdns.org --key СЕКРЕТ --folder data/basic --shift S01
Ключ можно задать переменной KDR_INGEST_KEY. Повторная отправка той же смены заменяет её, дубликатов нет.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pandas as pd

TABLES = ["shifts", "states", "messages", "notes", "quality", "cycles", "planned_breaks"]


def build_payload(folder: Path, dataset: str, title: str, shift: str = "") -> dict:
    tables = {}
    for name in TABLES:
        p = folder / f"{name}.csv"
        if not p.exists():
            continue
        df = pd.read_csv(p, encoding="utf-8-sig", dtype=str, keep_default_na=False)
        if shift and "shift_id" in df.columns:
            df = df[df["shift_id"] == shift]
        tables[name] = df.to_dict("records")
    return {"dataset": dataset, "title": title, "mode": "append", "tables": tables}


def send(url: str, key: str, payload: dict, timeout: float = 60) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/api/v1/ingest", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "X-API-Key": key}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode("utf-8") or "{}") | {"http": exc.code}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Отправка смен в OEE-систему по сети")
    ap.add_argument("--url", required=True)
    ap.add_argument("--key", default=os.getenv("KDR_INGEST_KEY", ""))
    ap.add_argument("--folder", default="data/unseen")
    ap.add_argument("--dataset", default="online")
    ap.add_argument("--title", default="Данные со станков по сети")
    ap.add_argument("--shift", default="", help="отправить только одну смену (например S11)")
    args = ap.parse_args(argv)
    if not args.key:
        print("[ОШИБКА] Нужен ключ: --key или переменная KDR_INGEST_KEY.")
        return 1
    res = send(args.url, args.key, build_payload(Path(args.folder), args.dataset, args.title, args.shift))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
