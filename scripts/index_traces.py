"""Проверяем вызовы модели по Jaeger и сохраняем указатель"""
from concurrent.futures import ThreadPoolExecutor
import json
from client import Client, read_jsonl
from experiment import ARTIFACTS


a = ARTIFACTS
selected = json.loads((a / "comparison.json").read_text())["decision"]["selected"]
turns = {}
for profile in ("baseline", "candidate"):
    for row in read_jsonl(a / f"eval-{profile}/attempts.jsonl"):
        for step in row["steps"]:
            result = step["result"]
            if result.get("model_calls") and not result.get("replayed"):
                turns[result["trace"]] = result
for n in (1, 4, 8):
    for result in read_jsonl(a / f"load-{selected}-{n}/requests.jsonl"):
        turns[result["trace"]] = result


def inspect(trace_id):
    values = Client().trace(trace_id)["data"][0]["spans"]
    calls = [json.loads(tag["value"]) for span in values if span["operationName"] == "llm.chat"
             for tag in span["tags"] if tag["key"] == "llm.call"]
    result = turns[trace_id]
    assert len(calls) == len(result["model_calls"]) and all(c["provider"] == "ollama" for c in calls)
    roots = [s for s in values if s["operationName"] == "agent.request"]
    assert roots and any(tag["key"] == "code.revision" and tag["value"] == result["revision"] for tag in roots[0]["tags"])
    return {"trace": trace_id, "revision": result["revision"], "request_id": result["id"],
            "ollama_calls": len(calls), "span_count": len(values)}


with ThreadPoolExecutor(max_workers=8) as pool:
    checked = list(pool.map(inspect, sorted(turns)))
(a / "trace-index.jsonl").write_text("".join(json.dumps(row) + "\n" for row in checked))
print("Связанные трассы:", len(checked))
