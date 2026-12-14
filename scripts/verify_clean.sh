#!/usr/bin/env bash
# Проверяем коммит в новом checkout и одноразовом Compose
set -euo pipefail
project_root="$(cd "$(dirname "$0")/.." && pwd)"
run_root="$(mktemp -d /tmp/rag-support-agent-verify.XXXXXXXX)"
commit="$(git -C "$project_root" rev-parse "${1:-HEAD}")"
evidence="$(cd "$project_root" && python3 -c 'from pathlib import Path; import os; print(Path(os.environ.get("VERIFY_OUT", "reports/artifacts/clean")).resolve())')"
mkdir -p "$evidence"
export COMPOSE_PROJECT_NAME="rag-support-agent-verify-$(date +%s)-$$"
export ENABLE_LAB=1 AGENT_CONFIG=baseline
: "${OLLAMA_URL:=http://host.docker.internal:11437}"
export OLLAMA_URL
read -r APP_PORT JAEGER_PORT < <(python3 - <<'PY'
import socket
with socket.socket() as a, socket.socket() as b:
    a.bind(("127.0.0.1", 0))
    b.bind(("127.0.0.1", 0))
    print(a.getsockname()[1], b.getsockname()[1])
PY
)
export APP_PORT JAEGER_PORT
git clone -q --no-local "$project_root" "$run_root/checkout"
cd "$run_root/checkout"
git checkout -q --detach "$commit"
git rev-parse HEAD
test ! -e .env
test -z "$(git --no-optional-locks status --porcelain)"
if [[ "${VERIFY_ARTIFACTS:-1}" == "1" ]]; then
    make verify
fi
export EXPERIMENT_REVISION="$(PYTHONPATH=scripts python3 -c 'from provenance import revision; print(revision())')"
cleanup() { make clean; }
trap cleanup EXIT
date -Iseconds
time make up
make seed
make health
make test
python3 scripts/client.py say acceptance "Каков максимальный размер одного файла на Team?" > "$evidence/cli.log"
PYTHONPATH=scripts python3 - "$evidence/cli.log" <<'PY'
import json
import sys
from pathlib import Path

from client import Client

text, separator, payload = Path(sys.argv[1]).read_text().rpartition("\n{\n")
assert separator and text.strip()
turn = json.loads("{\n" + payload)
assert turn["status"] == "completed" and turn["text_fragments"] > 0
assert any(call["provider"] == "ollama" and call["status"] == "ok" for call in turn["model_calls"])
trace, = Client().trace(turn["trace"])["data"]
assert trace["traceID"] == turn["trace"]
assert any(process["serviceName"] == "rag-support-agent" for process in trace["processes"].values())
print("CLI SSE и трасса Jaeger:", turn["trace"])
PY
make eval CONFIG=baseline ARGS="--smoke --repeats 1 --only eval-01 --out $evidence/eval"
make load CONFIG=baseline CONCURRENCY=1 ARGS="--smoke --count 1 --out $evidence/load"
DEMO_OUT="$evidence/demo" make demo
make down
