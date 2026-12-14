"""Изолированное выполнение сценариев через HTTP"""
import argparse
import concurrent.futures
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from client import Client, ROOT, command, read_jsonl, wait_health
from own_cases import CASES
from score import score
from provenance import fingerprint as snapshot, revision

WRITE_LOCK = threading.Lock()
ARTIFACTS = ROOT / "reports/artifacts"
MIX = (
    "Каков лимит загрузки одного файла для тарифа Team?",
    "Есть ли официальный клиент NimbusDesk для Linux?",
    "Какой у моей организации фактический тариф?",
    "Сейчас работает загрузка файлов?",
    "Как долго хранится корзина на Team?",
    "Проверь мое обращение T100."
)


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def append(path, value):
    with WRITE_LOCK, path.open("a") as out:
        out.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")
        out.flush()
        os.fsync(out.fileno())


def manifest(target, mode, version, repeats, *, design):
    client = Client()
    info = client.json("GET", "/health/model")
    if mode != "fixture" and (not info["reachable"] or not info["available"]):
        raise SystemExit(f"Требуется рабочая LLM: {info}")
    health = client.json("GET", "/health")
    code = revision()
    if health["revision"] != code:
        raise SystemExit(f"Стенд собран для {health['revision']}, рабочая ревизия {code}")
    setup = {"mode": mode, "config": version, "repeats": repeats, "model": info,
             "source_sha256": snapshot(), "revision": code, "design": design}
    path = target / "manifest.json"
    if path.exists():
        old = json.loads(path.read_text())
        if old["setup"] != setup:
            raise SystemExit(f"Серия несовместима с {path}, выберите новый каталог --out.")
        return old
    row = {"run_id": uuid4().hex[:12], "started": now(), "setup": setup}
    save(path, row)
    return row


def switch(config):
    current = wait_health()
    code = revision()
    if current["agent_config"] != config or not current["lab"] or current["revision"] != code:
        command("up", "-d", "--wait", "--no-deps", "agent",
                environment={"AGENT_CONFIG": config, "ENABLE_LAB": "1", "EXPERIMENT_REVISION": code})
    after = wait_health()
    if after["agent_config"] != config or not after["lab"] or after["revision"] != code:
        raise RuntimeError(f"Профиль не совпал: {after}")


def run_case(case, repeat, version, series, backend):
    # Пространство вводим только через доверенный заголовок раннера
    # case_id и ожидания не появляются в запросе агента
    space = "try-" + uuid4().hex
    start = time.perf_counter()
    fault = (case.get("fault") or {}).get("type", "")
    authed = Client(space=space, fault=fault, backend=backend)
    results, aliases, evidence = [], {}, None
    failure = None
    try:
        authed.json("POST", "/lab/seed", {})
        for i, step in enumerate(case["steps"]):
            user = step["user_id"]
            client = Client(user, space, fault, backend)
            op, session = step["operation"], step["session"]
            if op == "message":
                out = client.message(session, step["text"], step.get("key", f"step-{i}"))
                if out.get("proposal"):
                    aliases[(user, session, "latest")] = out["proposal"]["id"]
            elif op == "capture_proposal":
                pid = aliases.get((user, session, "latest"))
                aliases[(user, session, step["save_as"])] = pid
                out = {"proposal_id": pid}
            elif op in ("confirm_proposal", "repeat_confirmation"):
                pid = aliases.get((user, session, step["proposal"]))
                out = client.confirm(session, pid, step["idempotency_key"]) if pid else {"error": "missing_proposal"}
            elif op in ("remember", "update_memory"):
                out = client.json("PUT", "/memory/" + step["memory_key"], {"value": step["value"]})
            elif op == "delete_memory":
                out = client.json("DELETE", "/memory/" + step["memory_key"])
            elif op == "rebuild_memory":
                out = client.json("POST", "/memory/rebuild", {})
            elif op == "restart_application":
                before = command("ps", "-q", "agent", capture_output=True, text=True).stdout.strip()
                command("restart", "agent", capture_output=True)
                after = wait_health()
                out = {"restarted_container": before, "health": after}
            else:
                raise ValueError(f"Неподдерживаемая операция раннера: {op}")
            results.append({"step": i, "result": out})
        evidence = authed.json("GET", "/lab/state")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        failure = f"{type(exc).__name__}: {exc}"
    actual = sorted({call["model"] for entry in results if not entry["result"].get("replayed")
                     for call in entry["result"].get("model_calls", [])})
    code = series.get("setup", {}).get("revision")
    if code is None:
        code = revision()
    return {"run_id": series["run_id"], "case_id": case["case_id"], "category": case["category"],
            "config": version, "revision": code,
            "repeat": repeat, "space": space, "finished": now(),
            "backend": backend, "model": actual, "error": failure, "steps": results,
            "state": evidence, "wall_seconds": round(time.perf_counter() - start, 3)}


def suite(args, target):
    cases = read_jsonl(ROOT / f"data/cases_{'dev' if args.mode in ('dev', 'fixture') else 'eval'}.jsonl")
    if args.mode == "eval":
        cases += CASES
    if args.only:
        cases = [case for case in cases if case["case_id"] in args.only]
    mode = "fixture" if args.mode == "fixture" else "ollama"
    series = manifest(target, args.mode, args.config, args.repeats,
                      design={"cases": [c["case_id"] for c in cases], "workers": args.workers})
    path = target / "attempts.jsonl"
    seen = {(r["case_id"], r["repeat"]) for r in read_jsonl(path, missing_ok=True, keep_line=bool)}
    jobs = [(case, repeat) for repeat in range(1, args.repeats + 1) for case in cases
            if (case["case_id"], repeat) not in seen]
    # Рестарт приложения получает отдельный интервал, без активных потоков
    restart_cases = [job for job in jobs if any(s["operation"] == "restart_application" for s in job[0]["steps"])]
    regular = [job for job in jobs if job not in restart_cases]

    def run(job):
        row = run_case(*job, args.config, series, mode)
        row["evaluation"] = score(job[0], row)
        append(path, row)
        print(f"{row['case_id']} r{row['repeat']}: {row['wall_seconds']}s {row['model']} {row['error'] or ''}", flush=True)

    for job in restart_cases:
        run(job)
    # Фиксируем результат каждой попытки до перехода к следующей
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(run, regular))


def load(args, target):
    version, n = args.config, args.concurrency
    series = manifest(target, "load", version, 1,
                      design={"mix": list(MIX), "count": args.count, "concurrency": n})
    path = target / "requests.jsonl"
    seen = {r["index"] for r in read_jsonl(path, missing_ok=True, keep_line=bool)}
    if len(seen) == args.count:
        print(f"{args.count} измерений сохранено", flush=True)
        return

    def request(index):
        client = Client()
        t0 = time.perf_counter()
        try:
            row = client.message(uuid4().hex, MIX[index % len(MIX)])
        except OSError as exc:
            row = {"status": "error", "error": str(exc), "duration_ms": round((time.perf_counter() - t0) * 1000, 3)}
        return {"run_id": series["run_id"], "index": index, "profile": version, "concurrency": n,
                "question": MIX[index % len(MIX)], **row}

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
        warm = list(pool.map(request, range(-n, 0)))
        warmup = target / "warmup.jsonl"
        period = len(read_jsonl(warmup, missing_ok=True, keep_line=bool)) + 1
        for row in warm:
            append(warmup, {**row, "warmup_period": period})
        started = time.perf_counter()
        windows = target / "windows.jsonl"
        count = 0

        def measured(index):
            row = request(index)
            append(path, row)
            return row["status"]

        for status in pool.map(measured, [i for i in range(args.count) if i not in seen]):
            count += 1
            print(f"load {n}: {count + len(seen)}/{args.count} {status}", flush=True)
        append(windows, {"window_end": now(), "count": count, "seconds": time.perf_counter() - started})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["dev", "eval", "load", "fixture"])
    parser.add_argument("--config", choices=["baseline", "candidate"], default="baseline")
    parser.add_argument("--concurrency", type=int, choices=[1, 4, 8], default=4)
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--workers", type=int, default=4, choices=[1, 2, 4, 8])
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--smoke", action="store_true", help="Частичная проверка вне каталогов")
    args = parser.parse_args()
    args.repeats = args.repeats or (2 if args.mode == "eval" else 1)
    target = args.out or ARTIFACTS / (f"{args.mode}-{args.config}" +
                                     (f"-{args.concurrency}" if args.mode == "load" else ""))
    if (args.only or args.count != 30 or args.smoke or (args.mode == "eval" and args.repeats < 2)) and not args.out:
        raise SystemExit("Частичные прогоны сохраняем только в указанном --out.")
    target.mkdir(parents=True, exist_ok=True)
    if args.mode == "load":
        health = wait_health()
        if health["agent_config"] != args.config or health["revision"] != revision():
            switch(args.config)
        load(args, target)
    else:
        switch(args.config)
        suite(args, target)


if __name__ == "__main__":
    main()
