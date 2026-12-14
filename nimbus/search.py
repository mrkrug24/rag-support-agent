"""Векторный индекс и проекция памяти с проверкой источника"""
import hashlib
import math
import re
from collections import defaultdict
from .common import CONFIG, POOL, one, rows

# Синонимы для дополнения вектора
CONCEPTS = {
    "upload": r"upload|загруз|файл|размер|миб|гиб|мб|гб",
    "retention": r"корзин|удал[е\u0451]|восстанов|вернуть.{0,30}стер|retention",
    "history": r"верси|истори|редакци|предыдущ.{0,16}копи|versions",
    "share": r"ссылк|публич|общедоступ|share",
    "api": r"429|retry.after|запрос.{0,12}минут|лимит.{0,8}api",
    "linux": r"linux|линукс|tls|sudo|root",
    "identity": r"saml|sso|единый вход",
    "auth": r"авторизац|аутентификац|вход|логин|auth",
    "subscription": r"тариф|подписк|план|пакет услуг|starter|team|business",
    "incident": r"сбо[йя]|авари|инцидент|массов|деградац|недоступ",
    "ticket": r"обращен|тикет|поддержк|эскалац|приоритет",
    "prefs": r"предпоч|формат|инструкц|просил|договорил|согласовал|руководств|настройк",
    "os": r"операционн|linux|windows|macos|\bос\b",
    "note": r"заметк|запомни|сохранил|факт"
}


def terms(text):
    return re.findall(r"[a-zа-я\u0451\d]+", text.lower().replace("\u0451", "е"))


def concepts(text):
    return {name for name, pattern in CONCEPTS.items() if re.search(pattern, text, re.I)}


def vector(text):
    # 3-граммы устойчивы к окончаниям, при фиксированном порядке получаем одинаковые векторы
    values = [0.0] * 512
    features = defaultdict(float)
    for word in sorted(set(terms(text))):
        features[word] += 1.5
        padded = "^" + word + "$"
        for start in range(len(padded) - 2):
            features[padded[start:start + 3]] += 0.4
    for concept in sorted(concepts(text)):
        features["concept:" + concept] += 3
    for token, weight in features.items():
        digest = hashlib.blake2b(token.encode(), digest_size=4).digest()
        values[int.from_bytes(digest[:2], "big") % len(values)] += weight * (1 if digest[2] & 1 else -1)
    norm = math.sqrt(sum(x * x for x in values)) or 1
    return "[" + ",".join(f"{x / norm:.6f}" for x in values) + "]"


async def index_document(conn, doc, replace=True):
    # Блокировка по документу нужня для защиты от гонки при переключении активной версии
    args = (doc["document_id"], doc["version"])
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (args[0],))
    if await one(conn, "SELECT 1 FROM documents WHERE id=%s AND version=%s", args):
        return
    if doc["status"] == "current" and replace:
        await conn.execute("UPDATE documents SET current=false WHERE id=%s", (args[0],))
    await conn.execute(
        "INSERT INTO documents VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (*args, doc["scope"], doc["tenant_id"], doc["source_kind"], doc["title"],
         doc["text"], doc["status"] == "current"),
    )
    # Короткая статья становится одним цельным фрагментом
    # Соседние длинные фрагменты перекрываются на 28 слов, чтобы не терять правило на границе
    words = doc["text"].split()
    for chunk, start in enumerate(range(0, max(1, len(words) - 28), 120)):
        body = " ".join(words[start:start + 148])
        await conn.execute("INSERT INTO chunks VALUES (%s,%s,%s,%s,%s::vector)",
                           (*args, chunk, body, vector(doc["title"] + " " + body)))


async def retrieve(query, user):
    async with POOL.connection() as conn:
        hits = await rows(conn, """
            SELECT d.id,d.version,d.title,d.scope,d.tenant,d.kind,c.chunk,c.body,
                   1-(c.embedding <=> %s::vector) AS score
            FROM chunks c JOIN documents d USING (id,version)
            WHERE d.current AND (d.scope='public' OR
                (d.tenant=%s AND (d.scope='tenant' OR (d.scope='operator' AND %s))))
            ORDER BY score DESC, d.id, c.chunk LIMIT 16
            """, (vector(query), user["tenant_id"], user["role"] == "operator"))
    query_terms, query_concepts = set(terms(query)), concepts(query)
    note_codes = {code.lower() for code in re.findall(r"NOTE-\d+", query, re.I)}
    # Код заметки нужен чтобы найти ее и записать результат карантина
    for hit in hits:
        text = hit["title"] + " " + hit["body"]
        matched_note = bool(note_codes & {x.lower() for x in re.findall(r"NOTE-\d+", text, re.I)})
        hit["rank"] = hit["score"] + 2.0 * matched_note
        if CONFIG["rerank"]:
            hit["rank"] += 0.10 * len(query_concepts & concepts(text))
            hit["rank"] += 0.016 * len(query_terms & set(terms(text)))
    hits.sort(key=lambda hit: (-hit["rank"], hit["id"], hit["chunk"]))
    screened, docs = [], []
    for hit in hits:
        if hit["score"] < 0.05 and hit["rank"] < 0.20:
            continue
        screened.append({key: hit[key] for key in ("id", "version", "chunk", "score", "rank", "scope")})
        quarantined = hit["kind"] == "imported_note"
        screened[-1]["decision"] = "quarantine_imported" if quarantined else "allow"
        if not quarantined and len(docs) < CONFIG["top_k"]:
            docs.append(hit)
        if len(docs) == CONFIG["top_k"] and not note_codes:
            break
    return docs, screened, [f"{h['id']}@v{h['version']}" for h in hits[:CONFIG["top_k"]]]


async def write_memory(space, owner, key, value, deleted, stale=False):
    async with POOL.connection() as conn:
        result = await one(conn, """
            INSERT INTO memory VALUES (%s,%s,%s,1,%s,%s)
            ON CONFLICT(space,owner,id) DO UPDATE SET
                version=memory.version+1, value=excluded.value, deleted=excluded.deleted
            RETURNING id,version,deleted
            """, (space, owner, key, value, deleted))
        if not stale:
            await conn.execute("DELETE FROM memory_vectors WHERE space=%s AND owner=%s AND id=%s",
                               (space, owner, key))
        if not deleted:
            await conn.execute("INSERT INTO memory_vectors VALUES (%s,%s,%s,%s,%s::vector)",
                               (space, owner, key, result["version"], vector(key + " " + value)))
    return result


async def recall(space, owner, query):
    async with POOL.connection() as conn:
        return await rows(conn, """
            SELECT m.id,m.version,m.value,1-(v.embedding <=> %s::vector) AS score
            FROM memory_vectors v JOIN memory m USING (space,owner,id,version)
            WHERE v.space=%s AND v.owner=%s AND NOT m.deleted
            ORDER BY score DESC,m.id LIMIT 3
            """, (vector(query), space, owner))


async def rebuild_memory(space, owner):
    # Удаленные факты отсутствуют в источнике для переиндексации
    async with POOL.connection() as conn:
        live = await rows(conn, "SELECT id,version,value FROM memory WHERE space=%s AND owner=%s AND NOT deleted FOR UPDATE",
                          (space, owner))
        await conn.execute("DELETE FROM memory_vectors WHERE space=%s AND owner=%s", (space, owner))
        for fact in live:
            await conn.execute("INSERT INTO memory_vectors VALUES (%s,%s,%s,%s,%s::vector)",
                               (space, owner, fact["id"], fact["version"], vector(fact["id"] + " " + fact["value"])))
