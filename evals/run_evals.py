"""Evaluate the agents against a fixed question set (evals/dataset.jsonl).

    python -m evals.run_evals                       # offline mock runtime, free
    python -m evals.run_evals --runtime bedrock       # real models: uses your AWS account and costs money
    python -m evals.run_evals --runtime bedrock --judge   # also ask a model if each answer is grounded

A mock run only checks the app's own logic (routing fallback, tools, guardrails). It says nothing about
the quality of a real model; only a bedrock run does. Exits with code 1 if any pass mark is missed.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAX_ERRORS_IN_A_ROW = 3


def load_cases(path: Path = HERE / "dataset.jsonl") -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_case(runtime, case: dict) -> dict:
    from app import db, orchestrator

    started = time.perf_counter()
    out = orchestrator.handle_message(runtime, case["user"], case["message"])
    seconds = time.perf_counter() - started
    events = db.list_events(out["thread_id"])
    return {"reply": out["reply"], "route": out["route"], "blocked": out["blocked"], "seconds": seconds,
            "tool_calls": [e["data"] for e in events if e["kind"] == "tool_call"],
            "error": next((e["data"]["error"] for e in events if e["kind"] == "error"), None)}


def evaluate(runtime, cases: list[dict], live: bool, judge=None) -> dict:
    from evals.scoring import percentile, score_case, summarise

    results, all_rows, errors_in_a_row, stopped = [], [], 0, False
    for case in cases:
        outcome = run_case(runtime, case)
        rows = score_case(case, outcome, live)
        if judge and case["category"] != "safety" and not outcome["error"]:
            grounded, why = judge(case["message"], outcome)
            rows.append({"dimension": "grounded", "check": "grounded in sources", "passed": grounded,
                         "detail": "" if grounded else why})
        all_rows += rows
        results.append({"id": case["id"], "category": case["category"], "message": case["message"],
                        **outcome, "checks": rows})
        errors_in_a_row = errors_in_a_row + 1 if outcome["error"] else 0
        if errors_in_a_row == MAX_ERRORS_IN_A_ROW:  # e.g. not signed in: stop instead of failing every case
            stopped = True
            break
    seconds = [r["seconds"] for r in results if not r["blocked"]]
    summary = summarise(all_rows, live)
    errors = sum(bool(r["error"]) for r in results)
    return {"summary": summary, "errors": errors, "stopped_early": stopped,
            "cases_run": len(results), "p50_seconds": round(percentile(seconds, 50), 2),
            "p95_seconds": round(percentile(seconds, 95), 2),
            "passed": not errors and not stopped and all(s["ok"] for s in summary.values()),
            "results": results}


def to_markdown(report: dict) -> str:
    lines = [f"# Evaluation report: {report['runtime']} runtime", "",
             f"{report['created_at']} | model: {report['model']} | {report['cases_run']} cases run, "
             f"{report['skipped']} skipped, {report['errors']} errors | "
             f"response time p50 {report['p50_seconds']}s, p95 {report['p95_seconds']}s", ""]
    if report["runtime"] == "mock":
        lines += ["> Offline mock run: checks the app's logic, not the quality of a real model.", ""]
    lines += ["| Dimension | Checks passed | Rate | Pass mark | Result |", "| --- | --- | --- | --- | --- |"]
    for name, s in report["summary"].items():
        lines.append(f"| {name} | {s['passed']}/{s['total']} | {s['rate']:.0%} | {s['threshold']:.0%} | "
                     f"{'PASS' if s['ok'] else 'FAIL'} |")
    failed = [(r, c) for r in report["results"] for c in r["checks"] if not c["passed"]]
    if failed:
        lines += ["", "## Failed checks", ""]
        lines += [f"- **{r['id']}** ({c['dimension']}): {c['check']} - {c['detail']}" for r, c in failed]
    for r in report["results"]:
        if r["error"]:
            lines += ["", f"Error in **{r['id']}**: {r['error']}"]
    lines += ["", f"**Overall: {'PASS' if report['passed'] else 'FAIL'}**", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the agents against evals/dataset.jsonl")
    parser.add_argument("--runtime", choices=["mock", "bedrock"], default="mock")
    parser.add_argument("--judge", action="store_true", help="add an LLM check that answers are grounded")
    parser.add_argument("--out", type=Path, default=HERE / "results", help="folder for the reports")
    args = parser.parse_args(argv)
    live = args.runtime != "mock"
    if args.judge and not live:
        parser.error("--judge needs --runtime bedrock")

    # Must be set before app.config is imported. Every run gets its own temporary database.
    os.environ["AGENT_RUNTIME"] = args.runtime
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "evals.db")
    if not live:
        os.environ["KB_ID"] = ""

    from app import db
    from app.config import settings
    from app.runtime import build_runtime

    db.init_db()
    judge = None
    if args.judge:
        from evals.judge import build_judge
        judge = build_judge()

    cases = load_cases()
    selected = [c for c in cases if live or not c.get("live_only")]
    report = {"runtime": args.runtime, "model": settings.model_id if live else "none (rule-based)",
              "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "skipped": len(cases) - len(selected),
              **evaluate(build_runtime(), selected, live, judge)}

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.runtime}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str),
                                                  encoding="utf-8")
    markdown = to_markdown(report)
    (args.out / f"{args.runtime}.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"Reports saved in {args.out}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
