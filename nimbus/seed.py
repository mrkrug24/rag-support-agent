"""Создание схем, обновление индекса и повторение seed"""
import asyncio
import json
from psycopg.types.json import Jsonb
from .common import POOL, ROOT, STATE
from .search import index_document


async def seed():
    async with POOL.connection() as conn:
        await conn.execute((ROOT / "nimbus/schema.sql").read_text())
        for line in (ROOT / "data/knowledge.jsonl").read_text().splitlines():
            await index_document(conn, json.loads(line), replace=False)
        for obj in STATE["accounts"]:
            await conn.execute("INSERT INTO accounts VALUES (%s,%s) ON CONFLICT DO NOTHING",
                               (obj["tenant_id"], Jsonb(obj)))
        for obj in STATE["service_statuses"]:
            await conn.execute("INSERT INTO statuses VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                               (obj["service_id"], obj["region"], Jsonb(obj)))
        await seed_tickets(conn, "live")


async def seed_tickets(conn, space):
    # Обращения сохраняются, новая попытка получает свое пространство
    for obj in STATE["tickets"]:
        await conn.execute("INSERT INTO tickets VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                           (space, obj["ticket_id"], obj["user_id"], obj["tenant_id"], Jsonb(obj)))


async def main():
    await POOL.open()
    try:
        await seed()
        print("Схема, документы, аккаунты, статусы и обращения готовы")
    finally:
        await POOL.close()


if __name__ == "__main__":
    asyncio.run(main())
