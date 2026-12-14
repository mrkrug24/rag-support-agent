"""Настройки, контекст и подключение"""
import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import HTTPException
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "configs/agent.json").read_text())
STATE = json.loads((ROOT / "data/service_state.json").read_text())
USERS = {item["user_id"]: item for item in STATE["identities"]}
REVISION = os.getenv('EXPERIMENT_REVISION', 'development')
VERSION = os.getenv("AGENT_CONFIG", "baseline")
LLM_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.getenv("LLM_MODEL", "llama3.1:8b")
LAB = os.getenv("ENABLE_LAB") == "1"
POOL = AsyncConnectionPool(
    os.getenv("DATABASE_URL", "postgresql://nimbus:nimbus_local_lab@localhost/nimbus"),
    # Дедлайн запроса дополняеv пределом ожидания SQL
    kwargs={"row_factory": dict_row, "options": "-c statement_timeout=2200 -c lock_timeout=1500"},
    min_size=1, max_size=12, timeout=CONFIG["db_seconds"], reconnect_timeout=10, open=False,
)

provider = TracerProvider(resource=Resource.create({"service.name": "rag-support-agent"}))
if endpoint := os.getenv("OTLP_URL"):
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
tracer = provider.get_tracer("nimbusdesk")


@asynccontextmanager
async def lifespan(app):
    # Один пул на процесс, транзакции начинаются на взятом из пула соединении
    await POOL.open()
    await POOL.wait(timeout=15)
    try:
        yield
    finally:
        await POOL.close()
        provider.force_flush(timeout_millis=3000)


def authorized(value, key):
    expected = os.getenv(key, "")
    return bool(expected) and hmac.compare_digest(value or "", expected)


def identity(headers):
    token = headers.get("Authorization", "").removeprefix("Bearer ")
    for name, user in USERS.items():
        if authorized(token, "TOKEN_" + name.upper()):
            return user
    raise HTTPException(401, "Недействительный токен")


def namespace(headers):
    # Пространство доступно только доверенному раннеру
    space = headers.get("X-Lab-Space", "live")
    if space != "live" and not (LAB and authorized(headers.get("X-Lab-Key"), "TOKEN_LAB")):
        raise HTTPException(403, "Изолированные пространства доступны раннеру")
    if not space or len(space) > 90:
        raise HTTPException(400, "Недопустимое пространство")
    return space


def span_json(span, key, value):
    # Снимки строим из разрешенных полей, удаляем ключи
    text = json.dumps(value, ensure_ascii=False, default=str)
    for name, secret in os.environ.items():
        if name.startswith("TOKEN_") and secret:
            text = text.replace(secret, "[redacted]")
    span.set_attribute(key, text[:24000])


async def one(conn, sql, args=()):
    return await (await conn.execute(sql, args)).fetchone()


async def rows(conn, sql, args=()):
    return await (await conn.execute(sql, args)).fetchall()
