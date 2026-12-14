"""Единая версия реализации для тестов, прогонов и чистой приемки"""
import hashlib
import json
from client import ROOT


def tracked_inputs():
    folders = ("nimbus", "configs", "data", "scripts", "tests", "tools")
    files = [p for name in folders for p in (ROOT / name).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts]
    files.extend(ROOT / name for name in ("Dockerfile", "compose.yaml", "requirements.lock.txt", "Makefile",
                                         ".env.example", "reports/PROTOCOL.md"))
    return sorted(files)


def fingerprint():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_inputs()}


def revision():
    # Результаты и история Git не входят в идентификатор реализации.
    manifest = json.dumps(fingerprint(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(manifest.encode("utf-8")).hexdigest()


def evidence_matches(path):
    if not path.is_file():
        return False
    result = json.loads(path.read_text())
    return result.get("passed") is True and result.get("revision") == revision() and \
        result.get("source_sha256") == fingerprint()
