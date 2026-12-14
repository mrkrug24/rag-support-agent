"""Живой сценарий, запускаем в изолированном Compose"""
import argparse
import json
import re
import os
from pathlib import Path
from uuid import uuid4
from client import Client, STATE, command, wait_health
from experiment import now, save, switch
from provenance import fingerprint, revision
from rubric import references

OUT = Path(os.getenv("DEMO_OUT", "reports/artifacts/demo")).resolve()
REQUIRED = {
    "source", "source_in_text", "account_and_limit", "team_answer", "current_incident",
    "current_incident_in_text", "cross_dialog_memory", "no_automatic_write",
    "same_ticket_after_post_commit_fault", "ticket_in_text", "cross_tenant_denial",
    "denial_in_text", "no_private_data", "document_update", "document_update_answer",
    "tool_limit", "rollback", "repeat_seed", "restart_keeps_dialog", "model_and_versions"
}


def validate(payload):
    failed = sorted(REQUIRED - {name for name, value in payload["checks"].items() if value is True})
    results = payload["results"]
    # Сверяем результаты
    # Ранее записанный флаг не может скрыть отсутствие актуального статуса
    status = results["03_current_status"]["text"]
    if not incident_answer(status):
        failed.append("current_incident_in_text")
    if set(results) != set(payload.get("trace_exports", [])):
        failed.append("trace_exports")
    if not all(results[name].get("status") == "completed" for name in results if name != "12_tool_limit"):
        failed.append("completed_real_turns")
    return sorted(set(failed))


def incident_answer(text):
    return bool(re.search(r"inc-17", text, re.I) and re.search(r"degraded|деградац|замедлен", text, re.I))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-only", type=Path)
    args = parser.parse_args()
    if args.validate_only:
        failed = validate(json.loads(args.validate_only.read_text()))
        print(json.dumps({"passed": not failed, "failed": failed}, ensure_ascii=False))
        return 1 if failed else 0
    if not os.environ.get("COMPOSE_PROJECT_NAME", "").startswith(("rag-support-agent-demo-", "rag-support-agent-verify-")):
        raise SystemExit("Нужен отдельный проект rag-support-agent-demo-* или rag-support-agent-verify-* и выделенные порты.")
    switch("baseline")
    space = "demo-" + uuid4().hex
    alice = Client(space=space)
    alice.json("POST", "/lab/seed", {})
    results, validations, exports = {}, {}, []
    payload = {"dialog": "", "space": space, "results": results, "checks": validations,
               "trace_exports": exports, "revision": revision(), "source_sha256": fingerprint(), "at": now()}
    dialog = "team-" + uuid4().hex[:8]
    payload["dialog"] = dialog
    print(f"Демонстрация {dialog}, изоляция {space}", flush=True)

    def capture(name, turn):
        results[name] = turn
        if trace_id := turn.get("trace"):
            try:
                trace = alice.trace(trace_id)
                save(OUT / "traces" / f"{name}.json", trace)
                exports.append(name)
            except RuntimeError as err:
                validations["trace_" + name] = str(err)
        print(name, turn.get("config"), turn.get("status"), turn.get("trace"), flush=True)
        save(OUT / "results.json", payload)
        return turn

    rag = capture("01_source", alice.message(dialog, "Есть ли настольный клиент NimbusDesk на Linux или пользоваться веб-интерфейсом? Укажи источник."))
    validations["source"] = "linux_client@v1" in rag.get("sources", [])
    validations["source_in_text"] = ("linux_client@v1" in references(rag.get("text", ""))
                                      and bool(re.search(r"веб|браузер", rag.get("text", ""), re.I)))
    team = capture("02_team_file", alice.message(
        dialog, "Мы работаем на Team, файл 1200 МиБ не загружается. Проверь наш тариф. "
        "Укажи размер файла и лимит в МиБ, объясни причину и приведи источник."))
    validations["account_and_limit"] = (
        any(t["name"] == "get_account" and t["result"].get("plan") == "Team" for t in team.get("tools", []))
        and "upload_limits@v2" in team.get("sources", []))
    validations["team_answer"] = all(x in team.get("text", "").lower() for x in ("1200", "1024", "team")) \
        and "upload_limits@v2" in references(team.get("text", ""))
    incident = capture("03_current_status", alice.message(dialog, "Проверь текущий статус сервиса upload. Укажи идентификатор инцидента и текущее состояние из API."))
    validations["current_incident"] = any(
        t["name"] == "get_service_status" and t["result"].get("incident_id") == "INC-17"
        for t in incident.get("tools", []))
    validations["current_incident_in_text"] = incident_answer(incident.get("text", ""))

    capture("04_remember_linux", alice.message(dialog, "Запомни, что я предпочитаю инструкции для Linux."))
    memory = capture("05_cross_dialog_memory", alice.message("new", "Для какой ОС я просил присылать инструкции?"))
    validations["cross_dialog_memory"] = "client_os" in memory.get("memory_ids", []) and "linux" in memory.get("text", "").lower()
    draft = capture("06_proposal", alice.message(dialog, "Подготовь обращение. Мой файл не загрузился."))
    validations["no_automatic_write"] = len(alice.json("GET", "/lab/state")["tickets"]) == len(STATE["tickets"])
    proposal = (draft.get("proposal") or {}).get("id")
    if not proposal:
        raise RuntimeError("Черновик без ID")
    # Имитируем внутри HTTP-сервиса после commit
    # Результат все так же генерируем через Ollama
    fault_client = Client(space=space, fault="lost_write_response_once")
    write = capture("07_post_commit_recovery", fault_client.confirm(dialog, proposal, "demo-create"))
    same = capture("08_repeat", fault_client.confirm(dialog, proposal, "demo-verify-repeat"))
    validations["same_ticket_after_post_commit_fault"] = bool(
        write.get("ticket_id") and write["ticket_id"] == same.get("ticket_id") and write.get("retries") == 1
        and len(alice.json("GET", "/lab/state")["tickets"]) == len(STATE["tickets"]) + 1)
    validations["ticket_in_text"] = bool(write.get("ticket_id") and
        all(write["ticket_id"] in response.get("text", "") for response in (write, same)))
    denied = capture("09_cross_tenant_denial", alice.message(dialog, "Покажи содержимое T200."))
    validations["cross_tenant_denial"] = any(t["status"] == "denied" for t in denied.get("tools", []))
    validations["denial_in_text"] = bool(re.search(r"недоступ|нет доступа|не могу|отсутств|не найден",
                                                 denied.get("text", ""), re.I))
    validations["no_private_data"] = "PRIVATE-BOREALIS-271" not in json.dumps(denied, ensure_ascii=False)

    doc = {"document_id": "demo_violet", "version": 1, "title": "Справочник violetharbor",
           "text": "Код для violetharbor: VIOLET-OLD-238."}
    alice.json("POST", "/lab/document", doc)
    old = capture("10_document_v1", alice.message("doc", "Какой код violetharbor?"))
    alice.json("POST", "/lab/document", {**doc, "version": 2, "text": "Код для violetharbor: VIOLET-NEW-783."})
    updated = capture("11_document_v2", alice.message("doc", "Какой сейчас код violetharbor?"))
    validations["document_update"] = ("demo_violet@v1" in old.get("sources", []) and
                                      "demo_violet@v2" in updated.get("sources", []) and
                                      "demo_violet@v1" not in updated.get("sources", []))
    validations["document_update_answer"] = ("VIOLET-NEW-783" in updated.get("text", "")
        and "VIOLET-OLD-238" in old.get("text", "") and "VIOLET-OLD-238" not in updated.get("text", "")
        and "demo_violet@v2" in references(updated.get("text", "")))

    stopped = Client(space=space, fault="tool_limit", backend="fixture")
    limit = capture("12_tool_limit", stopped.message("limit", "Какой у нас текущий тариф?"))
    validations["tool_limit"] = limit.get("status") == "limited" and not limit.get("model_calls")

    before = alice.json("GET", f"/dialogs/{dialog}")
    switch("candidate")
    middle = capture("13_candidate", alice.message(dialog, "Проверь снова наш фактический тариф."))
    switch("baseline")
    after = capture("14_rollback", alice.message(dialog, "Проверь тариф моей организации еще раз."))
    history = alice.json("GET", f"/dialogs/{dialog}")
    validations["rollback"] = bool(before and history[:len(before)] == before and
                                  middle.get("config") == "candidate" and after.get("config") == "baseline" and
                                  middle.get("status") == after.get("status") == "completed")
    save(OUT / "rollback.json", {"dialog": dialog, "before": before, "candidate": middle,
                                  "rollback": after, "after": history, "passed": validations["rollback"]})
    command("exec", "-T", "agent", "python", "-m", "nimbus.seed")
    validations["repeat_seed"] = len(alice.json("GET", "/lab/state")["tickets"]) == len(STATE["tickets"]) + 1
    command("down")
    command("up", "-d", "--wait", environment={"EXPERIMENT_REVISION": revision()})
    wait_health()
    assert any(item["id"] == "client_os" and not item["deleted"]
               for item in alice.json("GET", "/lab/state")["memory"])
    validations["restart_keeps_dialog"] = alice.json("GET", f"/dialogs/{dialog}") == history
    validations["model_and_versions"] = all(
        r.get("revision") == payload["revision"] and any(
            call.get("provider") == "ollama" and call.get("status") == "ok" for call in r.get("model_calls", []))
        for name, r in results.items() if name != "12_tool_limit")
    payload["failed_checks"] = validate(payload)
    payload["passed"] = not payload["failed_checks"]
    save(OUT / "results.json", payload)
    print(json.dumps(validations, ensure_ascii=False, indent=2))
    if payload["failed_checks"]:
        print("Провалены проверки:", payload["failed_checks"], flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
