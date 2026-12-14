"""Подбор действий, валидация контрактов и HTTP-диспетчер"""
import os
import re
from time import perf_counter
import httpx
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from typing import Literal
from .common import CONFIG, POOL, span_json, tracer
from .domain import Ticket
from .search import retrieve

DOMAIN = os.getenv("DOMAIN_URL", "http://127.0.0.1:8081")


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Query(Empty):
    query: str = Field(min_length=1, max_length=2800)


class Service(Empty):
    service_id: Literal["upload", "search", "auth"]


class TicketId(Empty):
    ticket_id: str = Field(pattern=r"^T[0-9]{1,14}$")


class SearchResult(BaseModel):
    # Результат RAG проходит тот же контракт, что и HTTP-инструменты
    top_k: list[str]
    raw_top_k: list[str]
    screened: list[dict]
    filters: dict


class AccountResult(BaseModel):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class ServiceResult(Service):
    model_config = ConfigDict(extra="ignore")
    region: str
    status: Literal["operational", "degraded", "outage"]
    incident_id: str | None
    description: str


class TicketResult(Ticket):
    ticket_id: str
    status: str
    user_id: str
    tenant_id: str


INPUTS = {"search_knowledge": Query, "get_account": Empty, "get_service_status": Service,
          "get_ticket": TicketId, "create_ticket": Ticket}
OUTPUTS = {"search_knowledge": SearchResult, "get_account": AccountResult, "get_service_status": ServiceResult,
           "get_ticket": TicketResult, "create_ticket": TicketResult}


def service_for(text):
    if re.search(r"поиск|search|переиндекс|индексац", text, re.I):
        return "search"
    if re.search(r"вход|логин|auth|авторизац", text, re.I):
        return "auth"
    return "upload"


def is_proposal(text):
    return bool(re.search(r"(подготов|предлож|состав|созд[ао]|перепиш|замени|измени|обнови|поменяй|исправь|оформ|черновик|откро[йе]).{0,85}(обращен|тикет|заявк|черновик|текст)|"
                          r"(обращен|тикет|заявк).{0,85}(подготов|измени|поменяй|исправь|созда|черновик)", text, re.I))


def proposed_ticket(text, previous):
    # Модель не может менять исполнителя, подтверждение и доступ
    priority = "P3"
    match = re.search(r"\bP[23]\b", text, re.I)
    if match:
        priority = match.group().upper()
    elif previous:
        priority = previous["priority"]
    service = service_for(text)
    if previous and not re.search(r"загруз|поиск|вход|upload|search|auth", text, re.I):
        service = previous["service_id"]
    return {"service_id": service, "subject": text[:120], "description": text[:1500], "priority": priority}


def recall_intent(text):
    return bool(re.search(r"вспом|запом|помнишь|сохран[еи\u0451]|заметк|просил|договорил|согласовал|мо[е\u0451яюи].{0,15}предпоч",
                          text, re.I))


def plan(text, previous_question=""):
    # Распознаем намерения без идентификаторов и ответов тестов
    ticket = re.search(r"\bT[0-9]{1,14}\b", text, re.I)
    if ticket:
        return [("get_ticket", {"ticket_id": ticket.group().upper()})]
    if is_proposal(text) or (recall_intent(text) and not re.search(r"NOTE-\d+", text, re.I)):
        return []
    status = re.search(r"авари|массов|сбо[йя]|инцидент|"
                       r"(?:сейчас|сегодня|текущ|доступ|работает).{0,40}(?:вход|загруз|поиск|upload|search|auth)|"
                       r"(?:вход|загруз|поиск|upload|search|auth).{0,40}(?:сейчас|сегодня|доступен|работает|статус)", text, re.I)
    actions = []
    if status:
        query = text if re.search(r"вход|логин|загруз|поиск|upload|search|auth", text, re.I) else previous_question
        actions.extend([("get_account", {}), ("get_service_status", {"service_id": service_for(query)})])
    account = re.search(r"фактическ|текущ.{0,30}(?:тариф|подписк|план)|"
                        r"(?:наш[аеиуя]{0,2}|нами|у нас|организац|аккаунт).{0,40}(?:тариф|подписк|места|лимит|хранилищ|sso)|"
                        r"(?:тариф|подписк|квот|хранилищ).{0,40}(?:у нас|наш[аеиуя]{0,2}|организац)|"
                        r"(?:проверь|загрузить).{0,36}(?:тариф|team|starter|business)|"
                        r"работаем на|используем тариф|наш фактический|(?:на каком|какой|какому).{0,19}(?:пакет|план).{0,40}(?:подключ|команд|компан|организац|у нас)|(?:нашему|моему|текущему).{0,15}тариф|тариф.{0,30}сейчас|организац.{0,25}сейчас тариф|созда.{0,12}публичн", text, re.I)
    # В вопросе об общем правиле для названия тарифа не требуется чтение аккаунта
    explicit_general = re.search(r"для тарифа|на тарифе|по правилам тарифа", text, re.I)
    organization = re.search(r"у нас|наш[аеиуя]|моему|фактическ|проверь|организац", text, re.I)
    if account and not status and (not explicit_general or organization):
        actions.append(("get_account", {}))
    policy_question = re.search(r"sso|saml|лимит|крупн|больш|миб|гиб|ссылк|корзин", text, re.I)
    if (not actions or policy_question) and not re.fullmatch(r"(?:да|подтверждаю|согласен)[.!]?", text.strip(), re.I):
        actions.append(("search_knowledge", {"query": text}))
    return actions


async def run_tool(name, arguments, state, *, confirmed=False):
    # Проверяем схему до вызова, ключи и пространство берем из доверенного контекста
    start = perf_counter()
    status, result = "error", {}
    with tracer.start_as_current_span("tool." + name) as span:
        span_json(span, "tool.arguments", arguments)
        try:
            if name not in INPUTS or (name == "create_ticket" and not confirmed):
                raise ValueError("Операция запрещена")
            args = INPUTS[name].model_validate(arguments).model_dump()
            if state.fault == "invalid_tool" and not state.tools:
                raise ValueError("Инъекция невалидных аргументов")
            if name == "search_knowledge":
                if state.fault == "vector_unavailable":
                    raise ConnectionError("Векторное хранилище недоступно")
                docs, screened, raw = await retrieve(args["query"], state.user)
                state.docs = docs
                result = {"top_k": [f"{d['id']}@v{d['version']}" for d in docs], "screened": screened, "raw_top_k": raw,
                          "filters": {"current": True, "tenant": state.user["tenant_id"],
                                      "role": state.user["role"], "index": CONFIG["index_version"]}}
            else:
                result = await domain_call(name, args, state)
            # Проверяем результат до записи в аудит и передачи агенту
            result = OUTPUTS[name].model_validate(result).model_dump()
            if "tenant_id" in result and result["tenant_id"] != state.user["tenant_id"]:
                raise ValueError("Ответ HTTP вне доверенной области")
            status = "ok"
        except (ValueError, httpx.HTTPError, ConnectionError) as exc:
            status = "denied" if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404 else "error"
            result = {"error": "Обращение недоступно" if status == "denied" else type(exc).__name__}
        async with POOL.connection() as conn:
            await conn.execute("""
                INSERT INTO tool_audit(space,request_id,owner,name,args,result,status)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                """, (state.space, state.id, state.user["user_id"], name,
                      Jsonb(arguments), Jsonb(result), status))
        record = {"name": name, "args": arguments, "status": status, "result": result,
                  "elapsed_ms": round((perf_counter() - start) * 1000, 3)}
        span_json(span, "tool.result", record)
    state.tools.append(record)
    return record


async def domain_call(name, args, state):
    if state.fault == "http_tool_error":
        raise ConnectionError("Инъекция недоступности HTTP-сервиса")
    path = {"get_account": "/account", "get_service_status": "/status/" + args.get("service_id", ""),
            "get_ticket": "/ticket/" + args.get("ticket_id", ""), "create_ticket": "/ticket"}[name]
    headers = {"X-Domain-Key": os.environ["TOKEN_DOMAIN"], "X-User": state.user["user_id"],
               "X-Space": state.space, "Idempotency-Key": state.proposal_id or ""}
    if state.fault == "lost_write_response_once":
        headers["X-Fault"] = state.fault
    async with httpx.AsyncClient(base_url=DOMAIN, timeout=CONFIG["tool_seconds"], trust_env=False) as client:
        for attempt in range(2 if name == "create_ticket" else 1):
            try:
                response = await (client.post(path, headers=headers, json=args) if name == "create_ticket"
                                  else client.get(path, headers=headers))
                response.raise_for_status()
                return response.json()
            except httpx.TransportError:
                if name != "create_ticket" or attempt:
                    raise
                state.retries += 1
                with tracer.start_as_current_span("tool.retry") as span:
                    span.set_attribute("reason", "transport_after_possible_commit")
