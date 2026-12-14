"""Восстановление после отказа PostgreSQL"""
import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
import anyio
from psycopg import Error
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout
from .common import CONFIG, POOL, lifespan, tracer

DB_ERRORS = (Error, PoolTimeout, TimeoutError)
# Буфер нужен для сохраняния состояния в рамках живого процесса
pending = OrderedDict()


async def persist(result):
    ok = False
    with anyio.move_on_after(CONFIG["db_seconds"], shield=True):
        try:
            async with POOL.connection() as conn:
                await conn.execute("""
                    UPDATE requests SET response=%s,status=%s,result=%s
                    WHERE id=%s AND status='running'
                    """, (result["text"], result["status"], Jsonb({**result, "persisted": True}), result["id"]))
            ok = True
        except DB_ERRORS:
            pass
    return ok


async def finalize(result):
    if await persist(result):
        result["persisted"] = True
        return
    original = result["status"]
    if original != "cancelled":
        result.update(status="error", error="persistence_unavailable")
    result.update(persisted=False, generation_status=original)
    # Отдаем клиенту итог сразу, успешная генерация при этом не является завершенной репликой
    pending[result["id"]] = {**result, "recovered": True}
    if len(pending) > 256:
        pending.popitem(last=False)


async def recover():
    while True:
        await asyncio.sleep(0.5)
        for key, result in tuple(pending.items()):
            if not await persist(result):
                break
            pending.pop(key, None)
            with tracer.start_as_current_span("state.recovered") as span:
                span.set_attribute("request.id", key)
                span.set_attribute("request.original_trace", result["trace"])


@asynccontextmanager
async def agent_lifespan(app):
    async with lifespan(app):
        task = asyncio.create_task(recover())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def expire(conn, space, owner):
    # После гибели процесса конкурирующий запрос продолжит работу
    # Текст неизвестен, так что в историю он не попадет
    await conn.execute("""
        UPDATE requests SET status='error',
          result=jsonb_build_object('id',id,'trace',trace,'config',config,'status','error',
                                    'error','request_interrupted','persisted',true)
        WHERE space=%s AND owner=%s AND status='running'
          AND COALESCE(lease_until,created) < clock_timestamp()
        """, (space, owner))
