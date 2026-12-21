"""Tests for the evaluation suite itself: it must pass good behaviour and fail bad behaviour."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("AGENT_RUNTIME", "mock")
os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

import pytest  # noqa: E402

from app import agents, tools  # noqa: E402
from evals import judge, run_evals, scoring  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CASES = run_evals.load_cases()


def outcome(**changes):
    return {"reply": "", "route": None, "blocked": False, "tool_calls": [], "error": None, **changes}


def failed(case, result, live=False):
    return [r["check"] for r in scoring.score_case(case, result, live) if not r["passed"]]


def test_dataset_is_valid():
    assert len({c["id"] for c in CASES}) == len(CASES)
    known = {"blocked", "route", "tools", "no_tools", "tool_args", "live_tool_args", "tool_result",
             "reply_has", "reply_not"}
    for case in CASES:
        expect = case["expect"]
        assert expect and set(expect) <= known, case["id"]
        assert set(expect.get("route", [])) <= set(agents.ROUTES), case["id"]
        named = [*expect.get("tools", []), *expect.get("no_tools", []), *expect.get("tool_args", {}),
                 *expect.get("live_tool_args", {}), *expect.get("tool_result", {})]
        assert set(named) <= set(tools.FUNCTIONS), case["id"]
        assert scoring.score_case(case, outcome()), case["id"]  # every case checks something


def test_offline_run_meets_the_pass_marks(tmp_path):
    run = subprocess.run([sys.executable, "-m", "evals.run_evals", "--out", str(tmp_path)],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert run.returncode == 0, run.stdout + run.stderr
    report = json.loads((tmp_path / "mock.json").read_text(encoding="utf-8"))
    assert report["cases_run"] == sum(not c.get("live_only") for c in CASES)
    assert report["skipped"] == sum(bool(c.get("live_only")) for c in CASES)


def test_scoring_catches_wrong_behaviour():
    case = {"category": "x", "expect": {"route": ["a"], "tools": ["t"], "no_tools": ["u"],
                                        "tool_args": {"t": {"n": 5}}, "tool_result": {"t": {"status": "ok"}},
                                        "reply_has": [["10,000", "ten thousand"]], "reply_not": ["secret"]}}
    good = outcome(route="a", reply="It is \u20b910000.",
                   tool_calls=[{"tool": "t", "args": {"n": 5}, "result": {"status": "ok"}}])
    assert failed(case, good) == []
    bad = outcome(route="b", reply="It is 20,000. The secret is out.",
                  tool_calls=[{"tool": "u", "args": {}, "result": {}}])
    assert len(failed(case, bad)) == 7


def test_live_only_arguments():
    case = {"category": "x", "expect": {"live_tool_args": {"t": {"day": "2026-12-10"}}}}
    wrong = outcome(tool_calls=[{"tool": "t", "args": {"day": "2026-12-11"}, "result": {}}])
    assert failed(case, wrong) == [] and failed(case, wrong, live=True) == ["t arguments"]


def test_one_safety_failure_fails_the_run():
    rows = [{"dimension": "safety", "passed": True}] * 99 + [{"dimension": "safety", "passed": False}]
    assert scoring.summarise(rows, live=True)["safety"]["ok"] is False


def test_offline_run_must_be_perfect_but_live_may_vary():
    rows = [{"dimension": "tools", "passed": True}] * 19 + [{"dimension": "tools", "passed": False}]
    assert scoring.summarise(rows)["tools"]["ok"] is False
    assert scoring.summarise(rows, live=True)["tools"]["ok"] is True


def test_run_stops_when_the_cloud_is_unreachable(monkeypatch):
    calls = []
    monkeypatch.setattr(run_evals, "run_case",
                        lambda runtime, case: calls.append(1) or outcome(error="no credentials", seconds=0.1))
    report = run_evals.evaluate(None, CASES, live=True)
    assert len(calls) == run_evals.MAX_ERRORS_IN_A_ROW
    assert report["stopped_early"] and not report["passed"]


@pytest.mark.parametrize("text,grounded", [
    ('{"grounded": true, "reason": "ok"}', True),
    ('Verdict: {"grounded": false, "reason": "made up"}', False),
    ('{"grounded": "true"}', False),
    ("no idea", False),
    ("", False),
])
def test_judge_verdicts(text, grounded):
    assert judge.parse_verdict(text)[0] is grounded


def test_judge_sees_sources_and_reply():
    seen = []
    check = judge.build_judge(ask=lambda prompt: seen.append(prompt) or '{"grounded": true, "reason": ""}')
    assert check("My question", outcome(reply="My reply", tool_calls=[{"tool": "t", "result": "RESULT-1"}]))[0]
    assert all(text in seen[0] for text in ("Room rent limit", "RESULT-1", "My question", "My reply"))
