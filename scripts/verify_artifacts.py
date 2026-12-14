"""Приемка сохраненных серий и трасс"""
import argparse
import json
import re
from collections import Counter
from functools import partial
from pathlib import Path
from client import ROOT, Client, read_jsonl
from own_cases import CASES
from provenance import evidence_matches, fingerprint, revision
from demo import validate
from score import summarize

ART = ROOT / "reports/artifacts"
read_artifact_jsonl = partial(read_jsonl, keep_line=str.strip)


def read_json(path):
    return json.loads(path.read_text())


def verify_keys(actual, expected):
    counts = Counter(actual)
    return set(counts) == expected and set(counts.values()) == {1}


def casebook():
    return {c["case_id"]: c for c in read_artifact_jsonl(ROOT / "data/cases_eval.jsonl") + CASES}


def eval_series(root, profile, source=None):
    folder = root / f"eval-{profile}"
    setup = read_json(folder / "manifest.json")["setup"]
    cases = casebook()
    repeats = setup["repeats"]
    assert repeats >= 2 and set(setup["design"]["cases"]) == set(cases)
    assert setup["config"] == profile and setup["mode"] == "eval"
    code, hashes = source or (revision(), fingerprint())
    assert setup["revision"] == code and setup["source_sha256"] == hashes, folder
    rows = read_artifact_jsonl(folder / "attempts.jsonl")
    assert verify_keys(((r["case_id"], r["repeat"]) for r in rows),
                       {(case, rep) for case in cases for rep in range(1, repeats + 1)})
    for row in rows:
        expected_steps = cases[row["case_id"]]["steps"]
        assert row["backend"] == "ollama" and row["config"] == profile and row["revision"] == setup["revision"]
        assert row["model"] == [setup["model"]["configured"]] and len(row["steps"]) == len(expected_steps), row["case_id"]
        for step, evidence in zip(expected_steps, row["steps"]):
            if step["operation"] not in {"message", "confirm_proposal", "repeat_confirmation"}:
                continue
            result = evidence["result"]
            calls = result.get("model_calls", [])
            assert result["trace"] and result.get("config") == profile
            if step.get("expected_error"):
                assert not calls and result.get("error") == step["expected_error"], row["case_id"]
            elif not result.get("replayed"):
                assert calls and all(c["provider"] == "ollama" and c["model"] == setup["model"]["configured"] for c in calls)
            else:
                assert result["id"]
    return setup, rows


def verify(root):
    release = read_json(root / "comparison.json")
    selected = release["decision"]["selected"]
    assert selected in {"baseline", "candidate"}, selected
    assert evidence_matches(root / "tests.json"), "tests.json не соответствует текущей реализации"
    code, hashes = revision(), fingerprint()
    checks, trace_counts = {}, {}
    samples, ver = [], []
    for profile in ("baseline", "candidate"):
        setup, rows = eval_series(root, profile, (code, hashes))
        samples.append(rows)
        ver.append(setup)
        verdicts, summary = summarize(casebook(), rows)
        assert json.loads(json.dumps(verdicts)) == read_artifact_jsonl(root / f"eval-{profile}/verdicts.jsonl")
        # JSON преобразуем численные ключи повторов в строки
        assert json.loads(json.dumps(summary)) == release[f"eval-{profile}"]
        checks[profile] = len(rows)
    assert {k: v for k, v in ver[0].items() if k != "config"} == {k: v for k, v in ver[1].items() if k != "config"}
    real = {}
    for rows in samples:
        for record in rows:
            for step in record["steps"]:
                result = step["result"]
                if result.get("trace") and result.get("model_calls") and not result.get("replayed"):
                    real[result["trace"]] = len(result["model_calls"])
    for n in (1, 4, 8):
        directory = root / f"load-{selected}-{n}"
        setup = read_json(directory / "manifest.json")["setup"]
        assert setup["revision"] == code and setup["source_sha256"] == hashes and setup["model"] == ver[0]["model"]
        rows = read_artifact_jsonl(directory / "requests.jsonl")
        assert verify_keys((row["index"] for row in rows), set(range(30)))
        assert all(r["config"] == selected and r["revision"] == code and r["concurrency"] == n for r in rows)
        assert len(read_artifact_jsonl(directory / "warmup.jsonl")) >= n
        assert sum(w["count"] for w in read_artifact_jsonl(directory / "windows.jsonl")) == len(rows)
        for result in rows:
            real[result["trace"]] = len(result["model_calls"])
        checks[f"load_{n}"] = len(rows)
    trace_index = read_artifact_jsonl(root / "trace-index.jsonl")
    assert verify_keys((row["trace"] for row in trace_index), set(real))
    assert all(row["ollama_calls"] == real[row["trace"]] and row["revision"] == code for row in trace_index)
    demo = read_json(root / "demo/results.json")
    assert demo["passed"] and not validate(demo)
    assert demo["revision"] == code and demo["source_sha256"] == hashes
    for name in demo["trace_exports"]:
        path = root / "demo/traces" / (name + ".json")
        spans = read_json(path)["data"][0]["spans"]
        assert spans and demo["results"][name]["trace"] == spans[0]["traceID"]
        trace_counts[name] = len(spans)
    assert read_json(root / "demo/rollback.json")["passed"]
    assert read_json(root / "demo-negative.json")["rejected"]
    report = ROOT / "reports/REPORT.md"
    if report.is_file():
        for dest in re.findall(r"\[[^\]]+\]\(([^)]+)\)", report.read_text()):
            if "://" not in dest and not dest.startswith("#"):
                assert (report.parent / dest).exists(), dest
    # Проверяем снимок и перед выходом, если дерево менялось во время чтения
    assert (revision(), fingerprint()) == (code, hashes)
    return {"revision": code, "selected": selected, "complete": checks,
            "model_traces": len(trace_index), "demo_traces": trace_counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    evidence = verify(ART)
    if args.live:
        client = Client()
        evidence["live"] = client.json("GET", "/health")
        assert not evidence["live"]["lab"] and evidence["live"]["agent_config"] == evidence["selected"]
        assert evidence["live"]["revision"] == evidence["revision"]
        assert client.json("GET", "/health/model")["available"]
    rendered = json.dumps(evidence, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(rendered + "\n")
    print(rendered)


if __name__ == "__main__":
    main()
