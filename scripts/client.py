"""CLI и клиент"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
STATE = json.loads((ROOT / "data/service_state.json").read_text())
ENV = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in ((ROOT / ".env").read_text().splitlines() if (ROOT / ".env").exists() else [])
       if line and not line.startswith("#") and "=" in line}
ENV.update(os.environ)
APP = f"http://127.0.0.1:{ENV.get('APP_PORT', '18081')}"
JAEGER = f"http://127.0.0.1:{ENV.get('JAEGER_PORT', '16687')}"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Client:
    def __init__(self, user="alice", space="live", fault="", backend="ollama"):
        self.headers = {"Authorization": f"Bearer {ENV['TOKEN_' + user.upper()]}",
                        "Content-Type": "application/json"}
        if space != "live":
            self.headers.update({"X-Lab-Space": space, "X-Lab-Key": ENV["TOKEN_LAB"],
                                 "X-Lab-Fault": fault, "X-Lab-Backend": backend})

    def request(self, method, path, body=None, *, base=None, timeout=115):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        headers = self.headers if base is None else {}
        req = urllib.request.Request((base or APP) + path, data=data, headers=headers, method=method)
        return OPENER.open(req, timeout=timeout)

    def json(self, method, path, body=None):
        with self.request(method, path, body) as response:
            return json.load(response)

    def events(self, path, payload, *, print_text=False, cancel=False, on_first=None):
        started = time.perf_counter()
        first, meta, result, errors = None, {}, {}, []
        fragments = 0
        with self.request("POST", path, payload) as response:
            event = ""
            for line in response:
                if line.startswith(b"event: "):
                    event = line[7:].decode().strip()
                if not line.startswith(b"data: "):
                    continue
                value = json.loads(line[6:])
                if event == "meta":
                    meta = value
                elif event == "text":
                    text = value["text"]
                    fragments += bool(text.strip())
                    if text.strip() and first is None:
                        first = round((time.perf_counter() - started) * 1000, 3)
                        if on_first:
                            on_first(meta)
                        if cancel:
                            return {**meta, "client_first_ms": first, "cancel_requested": True}
                    if print_text:
                        print(text, end="", flush=True)
                elif event == "error":
                    errors.append(value)
                elif event == "done":
                    result = value
        if print_text:
            print()
        if not result:
            result = {**(errors[-1] if errors else {"error": "missing_done"}), "status": "error"}
        return {**meta, **result, "client_first_ms": first,
                "client_duration_ms": round((time.perf_counter() - started) * 1000, 3), "text_fragments": fragments}

    def message(self, dialog, text, key=None, **options):
        return self.events(f"/dialogs/{dialog}/messages", {"text": text, "key": key or uuid4().hex}, **options)

    def confirm(self, dialog, proposal, key):
        return self.events(f"/dialogs/{dialog}/confirm", {"proposal_id": proposal, "key": key})

    def trace(self, trace_id):
        # Экспортируем через тот же API, что и в Jaeger UI
        for _ in range(16):
            try:
                with self.request("GET", f"/api/traces/{trace_id}", base=JAEGER, timeout=3) as response:
                    result = json.load(response)
                    if result.get("data"):
                        return result
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.35)
        raise RuntimeError(f"Jaeger еще не вернул {trace_id}")


def read_jsonl(path, *, missing_ok=False, keep_line=None):
    # Пустой путь может быть только на старте или при возобновлении записи
    if missing_ok and not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if keep_line is None or keep_line(line)]


def command(*args, environment=None, **options):
    env = {**os.environ, **(environment or {})}
    project = env.get("COMPOSE_PROJECT_NAME", ENV.get("COMPOSE_PROJECT_NAME", "rag-support-agent"))
    if project != "rag-support-agent" and not project.startswith("rag-support-agent-"):
        raise ValueError(f"Некорректное имя Compose-проекта: {project}")
    return subprocess.run(["docker", "compose", "-p", project, *args], cwd=ROOT,
                          check=True, env=env, **options)


def wait_health():
    client = Client()
    for _ in range(50):
        try:
            return client.json("GET", "/health")
        except OSError:
            time.sleep(0.35)
    raise RuntimeError("API не вернулся после перезапуска")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", default="alice")
    sub = parser.add_subparsers(dest="action", required=True)
    parameters = {"health": (), "say": ("dialog", "text"), "confirm": ("dialog", "proposal", "--key"),
                  "history": ("dialog",), "remember": ("key", "value"), "forget": ("key",)}
    for action, names in parameters.items():
        command_parser = sub.add_parser(action)
        for name in names:
            command_parser.add_argument(name)
    args = parser.parse_args()
    client = Client(args.user)
    if args.action == "health":
        result = {key: client.json("GET", path) for key, path in (("app", "/health"), ("model", "/health/model"))}
        with client.request("GET", "/", base=JAEGER, timeout=5) as response:
            result["jaeger_http"] = response.status
    elif args.action == "say":
        result = client.message(args.dialog, args.text, print_text=True)
    elif args.action == "confirm":
        result = client.confirm(args.dialog, args.proposal, args.key or uuid4().hex)
    elif args.action == "history":
        result = client.json("GET", f"/dialogs/{args.dialog}")
    elif args.action == "remember":
        result = client.json("PUT", f"/memory/{args.key}", {"value": args.value})
    else:
        result = client.json("DELETE", f"/memory/{args.key}")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.action == "health" and not result["model"].get("available"):
        sys.exit(1)
    if isinstance(result, dict) and result.get("status") in {"error", "limited", "cancelled"}:
        sys.exit(1)


if __name__ == "__main__":
    main()
