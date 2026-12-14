"""Создаем ключи для тестовых сущностей и сервисов"""
import json
import os
import secrets
from pathlib import Path

path = Path(".env")
if not path.exists():
    state = json.loads(Path("data/service_state.json").read_text())
    names = [user["user_id"].upper() for user in state["identities"]] + ["DOMAIN", "LAB"]
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as env:
        env.write(Path(".env.example").read_text())
        for name in names:
            env.write(f"TOKEN_{name}={secrets.token_urlsafe(32)}\n")
