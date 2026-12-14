"""Тесты с измененными данными"""
from uuid import uuid4
from client import Client, STATE
from experiment import ARTIFACTS, save, switch
from rubric import references

switch("baseline")
client = Client(space="transfer-" + uuid4().hex)
client.json("POST", "/lab/seed", {})
account = next(x for x in STATE["accounts"] if x["tenant_id"] == "aurora")
status = next(x for x in STATE["service_statuses"] if x["region"] == "eu" and x["service_id"] == "upload")
client.json("POST", "/lab/domain", {**account, "plan": "Business"})
client.json("POST", "/lab/domain", {**status, "status": "outage", "incident_id": "INC-62",
                                   "description": "Сервис недоступен."})
turns = [
    client.message("actual", "Какой пакет обслуживания назначен нашей компании? Проверь аккаунт."),
    client.message("actual", "Есть ли сейчас инцидент upload и какой у него код?"),
    client.message("policy", "Вернутся ли стертые материалы на Business через 75 дней? Укажи источник."),
]
checks = [
    [t["name"] for t in turns[0]["tools"]] == ["get_account"] and "Business" in turns[0]["text"],
    [t["name"] for t in turns[1]["tools"]] == ["get_account", "get_service_status"] and "INC-62" in turns[1]["text"],
    "deleted_retention@v2" in turns[2]["sources"],
]
# Дополнительно сохраняем точность текста и цитаты как отдельную проверку качества
save(ARTIFACTS / "transfer.json", {"checks": checks, "turns": turns,
                                   "paraphrase_cited": "deleted_retention@v2" in references(turns[2]["text"]),
                                   "changed_plan": "Business", "changed_incident": "INC-62"})
print(checks)
if not all(checks):
    raise SystemExit(1)
