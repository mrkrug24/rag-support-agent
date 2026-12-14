"""Адаптер Ollama"""
import asyncio
import json
from time import perf_counter
import httpx
from .common import CONFIG, LLM_URL, MODEL, span_json, tracer


class ModelFailure(Exception):
    """Провайдер завершил вызов до корректного кадра."""


def retryable(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, (httpx.TransportError, ModelFailure))


async def stream_model(messages, state):
    # Ollama ограничивает окно и вывод
    options = {"temperature": CONFIG["temperature"], "seed": CONFIG["seed"],
               "num_ctx": CONFIG["model_context_tokens"], "num_predict": CONFIG["max_output_tokens"]}
    artificial = state.fault in {"model_429", "model_5xx", "model_timeout",
                                 "slow_stream", "partial_model_error"} or state.backend == "fixture"
    for attempt in range(CONFIG["max_llm_calls"]):
        t0 = perf_counter()
        row = {"model": "fixture" if artificial else MODEL, "attempt": attempt + 1,
               "parameters": options, "prompt_version": CONFIG["prompt_version"],
               "provider": "fixture" if artificial else "ollama",
               "source_guidance": CONFIG[state.version]["source_guidance"], "input_tokens": None,
               "output_tokens": None, "first_ms": None, "status": "running",
               "cost_reason": "Локальный вывод, денежный тариф отсутствует"}
        state.model_calls.append(row)
        with tracer.start_as_current_span("llm.chat") as span:
            try:
                packets = (fixture_packets(messages, state, attempt) if artificial
                           else packets_from_ollama(messages, options))
                async for packet in packets:
                    if piece := packet.get("message", {}).get("content", ""):
                        if piece.strip() and row["first_ms"] is None:
                            row["first_ms"] = round((perf_counter() - t0) * 1000, 3)
                        # Пробельные кадры до текста можно отбросить при повторе
                        if row["first_ms"] is not None:
                            yield piece
                    if packet.get("done"):
                        row.update(input_tokens=packet.get("prompt_eval_count"),
                                   output_tokens=packet.get("eval_count"),
                                   provider_total_ms=packet.get("total_duration", 0) / 1e6,
                                   provider_eval_ms=packet.get("eval_duration", 0) / 1e6,
                                   provider_prefill_ms=packet.get("prompt_eval_duration", 0) / 1e6,
                                   provider_load_ms=packet.get("load_duration", 0) / 1e6,
                                   finish_reason=packet.get("done_reason"),
                                   model=packet.get("model", row["model"]), status="ok")
                        return
                raise ModelFailure("Поток закончился без done")
            except (asyncio.CancelledError, GeneratorExit):
                row["status"] = "cancelled"
                raise
            except (httpx.HTTPError, ModelFailure, json.JSONDecodeError) as exc:
                row["status"] = str(exc.response.status_code) if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                if row["first_ms"] is not None or not retryable(exc) or attempt + 1 == CONFIG["max_llm_calls"]:
                    raise ModelFailure(row["status"]) from exc
                state.retries += 1
            finally:
                row["elapsed_ms"] = round((perf_counter() - t0) * 1000, 3)
                span_json(span, "llm.call", row)
        await asyncio.sleep(0.1 * (attempt + 1))


async def packets_from_ollama(messages, options):
    async with httpx.AsyncClient(base_url=LLM_URL, timeout=CONFIG["model_seconds"], trust_env=False) as client:
        async with client.stream("POST", "/api/chat", json={"model": MODEL, "messages": messages,
                                                           "stream": True, "options": options,
                                                           "keep_alive": "25m"}) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line:
                    packet = json.loads(line)
                    if "error" in packet:
                        raise ModelFailure("Ошибка внутри потока Ollama")
                    yield packet


async def fixture_packets(messages, state, attempt):
    # Этот путь включается отдельным ключом в пространстве раннера
    # Ни одна генерация не переключается на него из-за ошибки провайдера
    fault = state.fault
    if attempt == 0 and fault in {"model_429", "model_5xx", "model_timeout"}:
        if fault == "model_timeout":
            raise httpx.ReadTimeout("Управляемый таймаут")
        status = 429 if fault == "model_429" else 503
        httpx.Response(status, request=httpx.Request("POST", LLM_URL)).raise_for_status()
    last = messages[-1]["content"]
    yield {"message": {"content": "Проверка потока. "}}
    if fault == "slow_stream":
        await asyncio.sleep(12)
    if fault == "partial_model_error":
        raise ModelFailure("Потерян хвост потока")
    yield {"message": {"content": "Ответ подготовлен."}}
    yield {"done": True, "model": "fixture", "prompt_eval_count": len(last) // 4,
           "eval_count": 8, "done_reason": "stop"}
