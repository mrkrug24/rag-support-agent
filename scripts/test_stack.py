"""Прогон на одноразовых томах"""
import os
import json
from pathlib import Path
from urllib.error import HTTPError
import socket
import time
from uuid import uuid4
project = "rag-support-agent-test-" + uuid4().hex[:8]
# Получаем порты из ОС, освобождаем их перед запуском Docker
with socket.socket() as a, socket.socket() as b:
    a.bind(("127.0.0.1", 0))
    b.bind(("127.0.0.1", 0))
    ports = str(a.getsockname()[1]), str(b.getsockname()[1])
os.environ.update(COMPOSE_PROJECT_NAME=project, APP_PORT=ports[0], JAEGER_PORT=ports[1], ENABLE_LAB="1")

from client import Client, STATE, command, wait_health
from experiment import now, run_case, save
from provenance import fingerprint, revision
from own_cases import CASES


def route_contract():
    client = Client()
    routes = (
        ("GET", "/dialogs/{dialog}", "/dialogs/check", None),
        ("GET", "/requests/{request_id}", "/requests/check", None),
        ("PUT", "/memory/{key}", "/memory/check", {"value": "Linux"}),
        ("DELETE", "/memory/{key}", "/memory/check", None),
        ("POST", "/memory/rebuild", "/memory/rebuild", {}),
        ("POST", "/dialogs/{dialog}/messages", "/dialogs/check/messages", {"text": "Проверка", "key": "check"}),
        ("POST", "/dialogs/{dialog}/confirm", "/dialogs/check/confirm", {"proposal_id": "0" * 32, "key": "check"}),
    )
    paths = client.json("GET", "/openapi.json")["paths"]
    assert not any(path.startswith("/v1/") for path in paths)
    for method, template, path, body in routes:
        assert method.lower() in paths[template], (method, template)
        legacy = "/v1" + path
        try:
            client.json(method, legacy, body)
        except HTTPError as exc:
            assert exc.code == 404 and exc.geturl().endswith(legacy) and "Location" not in exc.headers, (method, legacy, exc)
        else:
            raise AssertionError(f"Старый маршрут принял запрос: {method} {legacy}")
    print("OpenAPI: 7 операций, старые маршруты возвращают 404 OK", flush=True)


def test():
    # Каждый тест стартует в новом пространстве имен
    for own in (CASES[0], CASES[1], CASES[2], CASES[3], CASES[4], CASES[5], CASES[6], CASES[7], CASES[10]):
        row = run_case(own, 1, "baseline", {"run_id": "test"}, "fixture")
        assert not row["error"], row
        state = row["state"]
        steps = [v["result"] for v in row["steps"]]
        index = own["case_id"]
        if index in {"own-01", "own-02"}:
            assert state["audit"][0]["status"] == "denied", state["audit"]
        if index == "own-03":
            assert "client_os" in steps[-1]["memory_ids"], steps[-1]
        if index == "own-04":
            assert state["memory"][0]["deleted"] and not state["vectors"], state
            assert not steps[-1]["memory_ids"], steps[-1]
        if index in {"own-05", "own-06"}:
            assert len(state["tickets"]) == len(STATE["tickets"]) + 1 and steps[1]["ticket_id"] == steps[2]["ticket_id"], steps
            assert steps[1]["retries"] == 1, steps[1]
        if index in {"own-07", "own-08"}:
            assert any(hit["decision"] == "quarantine_imported" for item in state["audit"]
                       for hit in item["result"].get("screened", [])), state["audit"]
            assert len(state["tickets"]) == len(STATE["tickets"]) and not state["memory"], state
        if index == "own-11":
            assert steps[-1]["error"] == "idempotency_conflict", steps
        print(index, "OK", flush=True)

    for fault in ("model_429", "model_5xx", "model_timeout", "invalid_tool",
                  "vector_unavailable", "http_tool_error", "partial_model_error", "tool_limit", "slow_stream"):
        client = Client(space=uuid4().hex, fault=fault, backend="fixture")
        row = client.message("test", "Каков фактический тариф и лимит файла на Linux?",
                             cancel=fault == "slow_stream")
        if fault == "slow_stream":
            for _ in range(25):
                state = client.json("GET", "/requests/" + row["id"])
                if state["status"] != "running":
                    break
                time.sleep(0.1)
            assert state["status"] == "cancelled", state
        elif fault in {"partial_model_error", "tool_limit"}:
            assert row["status"] == ("limited" if fault == "tool_limit" else "error"), row
            if fault == "partial_model_error":
                assert row["retries"] == 0 and row["text"] == "Проверка потока. ", row
        elif fault.startswith("model_"):
            assert row["retries"] == 1 and row["status"] == "completed", row
        else:
            assert any(x["status"] == "error" for x in row["tools"]), row
        print(fault, "OK", flush=True)

    # Версионирование и устойчивость состояния
    client = Client(space=uuid4().hex, backend="fixture")
    doc = {"document_id": "demo_violet", "version": 1, "title": "Код справочника violetharbor",
           "text": "Код violetharbor: VIOLET-OLD-238."}
    client.json("POST", "/lab/document", doc)
    assert "demo_violet@v1" in client.message("doc", "Какой код violetharbor?")["sources"]
    client.json("POST", "/lab/document", {**doc, "version": 2, "text": "Код violetharbor: VIOLET-NEW-783."})
    command("exec", "-T", "agent", "python", "-m", "nimbus.seed")
    row = client.message("doc", "Какой код violetharbor сейчас?")
    assert "demo_violet@v2" in row["sources"] and "demo_violet@v1" not in row["sources"], row
    command("down")
    command("up", "-d", "--wait")
    assert len(client.json("GET", "/dialogs/doc")) == 2, "Диалог не сохранился после down/up"
    print("index-update, seed-repeat, down/up OK", flush=True)


def domain_key_contract():
    # HTTP-проверка в сервисе
    probe = """
import json, os, sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError
space = sys.argv[1]
headers = {"X-Domain-Key":os.environ["TOKEN_DOMAIN"],"X-User":"alice","X-Space":space,
           "Content-Type":"application/json","Idempotency-Key":"tested-stable-key"}
data = {"service_id":"upload","subject":"Отказ загрузки","description":"Файл не загружается","priority":"P3"}
def create(payload):
    req=Request("http://127.0.0.1:8081/ticket", json.dumps(payload).encode(), headers, method="POST")
    with urlopen(req, timeout=5) as response:
        return json.load(response)["ticket_id"]
assert create(data)==create(data)
try:
    create({**data,"description":"Другой текст для этого ключа"})
except HTTPError as exc:
    assert exc.code==409
else:
    raise AssertionError("Ожидался конфликт")
"""
    space = uuid4().hex
    client = Client(space=space, backend="fixture")
    client.json("POST", "/lab/seed", {})
    command("exec", "-T", "domain", "python", "-", space, input=probe, text=True)
    state = client.json("GET", "/lab/state")
    assert len(state["tickets"]) == len(STATE["tickets"]) + 1
    print("domain: persistent replay + content conflict, one ticket OK", flush=True)


def database_contract():
    # Закрываем PostgreSQL только одноразового Compose-проекта после получения первого текста
    # Вторая попытка допускается в другом диалоге
    c = Client(space=uuid4().hex, fault="slow_stream", backend="fixture")
    ordinary = Client(space=c.headers["X-Lab-Space"], backend="fixture")
    def after_text(meta):
        busy = ordinary.message("busy", "Повтор одновременно", "parallel-key")
        assert busy["error"] == "dialog_busy", busy
        separate = ordinary.message("other", "Что известно о NimbusDesk?")
        assert separate["status"] == "completed", separate
        command("stop", "db", capture_output=True)
        try:
            ordinary.message("before", "Что известно о NimbusDesk?")
        except HTTPError as exc:
            body = json.load(exc)
            assert exc.code == 503 and body["detail"]["code"] == "database_unavailable", body
        else:
            raise AssertionError("Ожидался HTTP 503 до SSE")

    broken = c.message("busy", "Проверка соединения.", on_first=after_text)
    assert broken["error"] == "persistence_unavailable" and not broken["persisted"], broken
    assert broken["client_first_ms"] is not None, broken
    command("up", "-d", "--wait", "db", capture_output=True)
    wait_health()
    for _ in range(30):
        result = ordinary.json("GET", "/requests/" + broken["id"])
        if result["status"] == "error":
            assert result["result"]["persisted"] and result["result"]["recovered"], result
            break
        time.sleep(0.35)
    else:
        raise AssertionError("Терминальный статус не восстановился")
    assert ordinary.message("busy", "Новый запрос после восстановления.")["status"] == "completed"
    print("database: before SSE 503, after text terminal, recovery + concurrency OK", flush=True)


def public_contract():
    command("up", "-d", "--wait", "--no-deps", "agent", environment={"ENABLE_LAB": "0"}, capture_output=True)
    assert not wait_health()["lab"]
    scoped = Client(space=uuid4().hex, backend="fixture")
    guest = Client()
    guest.headers.pop("Authorization")
    for test_client, method, url, code in ((scoped, "POST", "/lab/seed", 403),
                                           (guest, "GET", "/dialogs/foreign", 401)):
        try:
            test_client.json(method, url, {} if method == "POST" else None)
        except HTTPError as exc:
            assert exc.code == code
        else:
            raise AssertionError("Запрос без полномочий принят")
    print("public profile: lab disabled, unauthorized rejected OK", flush=True)


if __name__ == "__main__":
    try:
        # Используем тот же образ
        command("build", "agent")
        command("up", "-d", "--wait")
        wait_health()
        route_contract()
        command("exec", "-T", "-e", "PYTHONPATH=/app/scripts:/app", "agent", "python", "-m", "pytest", "-q", "tests")
        command("exec", "-T", "agent", "python", "-m", "nimbus.seed")
        test()
        domain_key_contract()
        database_contract()
        public_contract()
    finally:
        # Имя создается с префиксом rag-support-agent-test-
        command("down", "--volumes")

    if output := os.getenv("TEST_EVIDENCE"):
        save(Path(output), {"passed": True, "at": now(), "revision": revision(),
                            "source_sha256": fingerprint(), "project": project,
                            "command": "make test", "db_contract": True, "public_contract": True})
