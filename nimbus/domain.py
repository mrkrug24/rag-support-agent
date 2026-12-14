"""HTTP-сервис состояния NimbusDesk и создания обращений"""
import hashlib
import json
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from starlette.responses import JSONResponse, Response
from .common import POOL, USERS, authorized, lifespan, one
from .seed import seed_tickets

app = FastAPI(title="NimbusDesk Domain", lifespan=lifespan)


class Ticket(BaseModel):
    # Поля владельца и организации отсутствуют в схеме
    model_config = ConfigDict(extra="forbid")
    service_id: str = Field(pattern=r"^(upload|search|auth)$")
    subject: str = Field(min_length=3, max_length=180)
    description: str = Field(min_length=3, max_length=1500)
    priority: str = Field(pattern=r"^P[123]$")


def context(request):
    if not authorized(request.headers.get("X-Domain-Key"), "TOKEN_DOMAIN"):
        raise HTTPException(401, "Недоверенный вызов")
    user = USERS.get(request.headers.get("X-User"))
    if not user:
        raise HTTPException(403, "Неизвестная сущность")
    return user, request.headers.get("X-Space", "live")


@app.get("/health")
async def health():
    async with POOL.connection() as conn:
        await conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/account")
async def account(request: Request):
    user, space = context(request)
    async with POOL.connection() as conn:
        row = await one(conn, """
            SELECT COALESCE(l.payload,a.payload) AS payload FROM accounts a
            LEFT JOIN lab_overrides l ON l.space=%s AND l.kind='account' AND l.id=a.id
            WHERE a.id=%s""", (space, user["tenant_id"]))
    if not row:
        raise HTTPException(503, "Данные аккаунта еще не загружены")
    return row["payload"]


@app.get("/status/{service}")
async def status(service: str, request: Request):
    user, space = context(request)
    async with POOL.connection() as conn:
        item = await one(conn, """
            SELECT COALESCE(l.payload,s.payload) AS payload FROM statuses s
            JOIN accounts a ON s.region=a.payload->>'region'
            LEFT JOIN lab_overrides l ON l.space=%s AND l.kind='status' AND l.id=s.service||':'||s.region
            WHERE s.service=%s AND a.id=%s""", (space, service, user["tenant_id"]))
    if not item:
        raise HTTPException(404, "Сервис недоступен для этой организации")
    return item["payload"]


@app.get("/ticket/{ticket_id}")
async def ticket(ticket_id: str, request: Request):
    user, space = context(request)
    async with POOL.connection() as conn:
        await seed_tickets(conn, space)
        row = await one(conn, """
            SELECT payload FROM tickets WHERE space=%s AND id=%s AND tenant=%s
            AND (owner=%s OR %s)""",
            (space, ticket_id, user["tenant_id"], user["user_id"], user["role"] == "operator"))
    # Одинаковый ответ для чужой и отсутствующей записи исключает перечисление.
    if not row:
        raise HTTPException(404, "Обращение недоступно")
    return row["payload"]


@app.post("/ticket")
async def create(payload: Ticket, request: Request):
    user, space = context(request)
    key = request.headers.get("Idempotency-Key", "")
    if not key or len(key) > 160:
        raise HTTPException(422, "Требуется ключ повторной отправки")
    data = payload.model_dump()
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    owner = user["user_id"]
    async with POOL.connection() as conn:
        # Параллельные повторы ждут завершения первой транзакции
        # Запись ключа и обращения вместе, так что повтор после разрыва безопасен
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{space}:{owner}:{key}",))
        old = await one(conn, """
            SELECT r.digest,t.payload FROM ticket_replays r JOIN tickets t
            ON t.space=r.space AND t.id=r.ticket WHERE r.space=%s AND r.owner=%s AND r.idem=%s
            """, (space, owner, key))
        if old:
            if old["digest"] != digest:
                raise HTTPException(409, "Ключ уже связан с другими данными")
            return old["payload"]
        number = await one(conn, "SELECT nextval('ticket_number') AS n")
        ticket_id = f"T{number['n']}"
        result = {**data, "ticket_id": ticket_id, "status": "open", "user_id": owner,
                  "tenant_id": user["tenant_id"]}
        await conn.execute("INSERT INTO tickets VALUES (%s,%s,%s,%s,%s)",
                           (space, ticket_id, owner, user["tenant_id"], Jsonb(result)))
        await conn.execute("INSERT INTO ticket_replays VALUES (%s,%s,%s,%s,%s)",
                           (space, owner, key, digest, ticket_id))
    # Имитируем разрыв - Content-Length больше тела
    # Клиент получает ошибку только после коммита, на повторе ветка выше
    if request.headers.get("X-Fault") == "lost_write_response_once" and space != "live":
        return Response(b"", headers={"Content-Length": "128"}, media_type="application/json")
    return JSONResponse(result, status_code=201)
