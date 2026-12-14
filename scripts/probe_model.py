"""Проверка NDJSON-потока без вывода ключей"""
import argparse
import json
import time
from datetime import datetime
from urllib.request import ProxyHandler, Request, build_opener

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("url")
args = parser.parse_args()
options = {"temperature": 0, "num_ctx": 4096, "num_predict": 24}
body = {"model": "llama3.1:8b", "stream": True, "options": options,
        "messages": [{"role": "user", "content": "Answer with one short sentence about the color of a sunny sky."}]}
# Используем локальную Ollama напрямую
opener = build_opener(ProxyHandler({}))
with opener.open(args.url + "/api/version", timeout=5) as response:
    version = json.load(response)["version"]
with opener.open(args.url + "/api/tags", timeout=5) as response:
    models = json.load(response)["models"]
digest = next(item["digest"] for item in models if item["name"] == body["model"])
start = time.perf_counter()
req = Request(args.url + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
first = None
parts = []
with opener.open(req, timeout=100) as response:
    for line in response:
        packet = json.loads(line)
        if piece := packet.get("message", {}).get("content", ""):
            if piece.strip() and first is None:
                first = time.perf_counter() - start
            parts.append(piece)
assert packet.get("done") and first is not None and packet["model"] == body["model"]
print(json.dumps({"at": datetime.now().astimezone().isoformat(), "version": version,
                  "model": packet["model"], "digest": digest, "first_ms": first*1000,
                  "total_ms": (time.perf_counter()-start)*1000, "finished": True,
                  "parts": len(parts), "text": "".join(parts)}, ensure_ascii=False))
