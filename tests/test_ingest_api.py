"""Приём данных по сети: ключ, проверка, запись в базу, отсутствие дублей, выгрузка результатов."""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ingest_api  # noqa: E402
import ingest_client  # noqa: E402
import store  # noqa: E402

DATA = ROOT / "data"
KEY = "test-key-12345"


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("KDR_DB_PATH", str(tmp_path / "api.db"))
    srv = ingest_api.serve("127.0.0.1", 0, KEY)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _get(url, key=KEY):
    req = urllib.request.Request(url, headers={"X-API-Key": key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_health_open_and_key_required(server):
    assert _get(server + "/api/v1/health", key=None) == (200, {"status": "ok"})
    assert _get(server + "/api/v1/datasets", key=None)[0] == 401
    assert _get(server + "/api/v1/datasets", key="wrong")[0] == 401


def test_ingest_s01_gives_76_percent_and_no_duplicates(server):
    payload = ingest_client.build_payload(DATA / "basic", "net", "Сеть", "S01")
    r1 = ingest_client.send(server, KEY, payload)
    assert r1["ok"] and r1["shifts_added"] == 1 and r1["dataset"] == "net"
    ingest_client.send(server, KEY, payload)                       # повторная отправка той же смены
    r3 = ingest_client.send(server, KEY, payload)
    assert r3["shifts_total"] == 1                                 # дубликатов нет
    code, res = _get(server + "/api/v1/results?dataset=net")
    assert code == 200 and len(res["shifts"]) == 1
    assert round(res["shifts"][0]["oee"] * 100, 4) == 76.0 and res["shifts"][0]["good"] == 1368
    data = store.load_dataset("net")                               # данные из сети читаются приложением
    assert len(data["states"]) > 0 and len(data["cycles"]) == 720
    code, ds = _get(server + "/api/v1/datasets")
    assert code == 200 and ds["datasets"][0]["id"] == "net"


def test_append_second_shift_and_bad_requests(server):
    ingest_client.send(server, KEY, ingest_client.build_payload(DATA / "basic", "net", "Сеть"))
    r = ingest_client.send(server, KEY, ingest_client.build_payload(DATA / "unseen", "net", "Сеть", "S11"))
    assert r["ok"] and r["shifts_total"] == 2                       # смены добавляются к набору
    bad = ingest_client.send(server, KEY, {"dataset": "x", "tables": {"shifts": [{"machine_id": "A"}], "states": []}})
    assert not bad["ok"] and bad["http"] == 422 and "shifts" in bad["error"]     # понятная ошибка проверки
    unk = ingest_client.send(server, KEY, {"tables": {"lol": []}})
    assert unk["http"] == 422 and "Неизвестные таблицы" in unk["error"]
    nokey = ingest_client.send(server, "bad", {"tables": {}})
    assert nokey["http"] == 401


def test_invalid_json_and_missing_dataset(server):
    req = urllib.request.Request(server + "/api/v1/ingest", data=b"not json", method="POST",
                                 headers={"X-API-Key": KEY, "Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=20)
    assert e.value.code == 400
    assert _get(server + "/api/v1/results?dataset=nope")[0] == 404
    assert _get(server + "/api/v1/results")[0] == 400


def test_main_requires_key(monkeypatch, capsys):
    monkeypatch.delenv("KDR_INGEST_KEY", raising=False)
    assert ingest_api.main([]) == 1
    assert "KDR_INGEST_KEY" in capsys.readouterr().out
