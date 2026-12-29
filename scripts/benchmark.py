#!/usr/bin/env python3
"""Internal benchmark suite runner (SWE-bench style, RESEARCH.md).

Fixed tasks in benchmarks/benchmarks.json. Dispatches the manager
build workflow SEQUENTIALLY (one build at a time, shared 40 RPM),
waits for each run, and records pass/fail stage, model requests and
judge-skip into benchmarks/results.json. A benchmark passes only if
publish succeeds AND the visual judge actually ran (owner policy
publishes unjudged on judge 503, marked; that is never a pass here).

Usage:
  benchmark.py --list
  benchmark.py --validate
  benchmark.py --run dashboard [--wait]     (default: wait)
  benchmark.py --run all
  benchmark.py --record-manual '<json>'     (observed external run)

Token: GITHUB_TOKEN env (in Actions: github.token with actions:write;
workflow_dispatch is one of the two events GITHUB_TOKEN may trigger).
The ohadiyy author gate in build.yml is unchanged: benchmark issues
must be authored by ohadiyy.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFS = ROOT / "benchmarks" / "benchmarks.json"
RESULTS = ROOT / "benchmarks" / "results.json"
REPO = os.environ.get("GITHUB_REPOSITORY", "Ohad-apps/manager-app")
TOKEN = os.environ.get("GITHUB_TOKEN", "")


def load_defs():
    data = json.loads(DEFS.read_text())
    return data["benchmarks"]


def validate_defs(benchmarks=None):
    """Deterministic definition checks. Returns list of problems."""
    problems = []
    benchmarks = load_defs() if benchmarks is None else benchmarks
    ids = [b.get("id") for b in benchmarks]
    if len(ids) != len(set(ids)):
        problems.append("duplicate benchmark ids")
    for b in benchmarks:
        for field in ("id", "repo", "kind", "acceptance"):
            if not b.get(field):
                problems.append(f"{b.get('id')}: missing {field}")
        if not isinstance(b.get("acceptance"), list) or \
                len(b.get("acceptance") or []) < 3:
            problems.append(f"{b.get('id')}: needs >=3 acceptance criteria")
        if b.get("issue") is None and not b.get("create_issue"):
            problems.append(
                f"{b.get('id')}: no issue number and no create_issue spec")
        if b.get("create_issue"):
            spec = b["create_issue"]
            if not str(spec.get("title", "")).startswith("[manager]"):
                problems.append(f"{b['id']}: create_issue title must "
                                "start with [manager] (author/title gate)")
            if b["repo"] not in str(spec.get("body", "")):
                problems.append(f"{b['id']}: create_issue body must name "
                                f"destination repo {b['repo']}")
    return problems


def api(method, path, body=None):
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {TOKEN}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def ensure_issue(bench):
    """Return (issue number, created_now). Creating a [manager] issue
    itself triggers the build workflow (issues: opened), so a fresh
    issue must NOT also be dispatched or two builds would race."""
    if bench.get("issue"):
        return bench["issue"], False
    spec = bench["create_issue"]
    # Reuse an existing benchmark issue with the same title instead
    # of creating duplicates on rerun. Author MUST be ohadiyy: the
    # build gate rejects anyone else, and an issue created with
    # GITHUB_TOKEN (github-actions[bot]) neither passes the gate nor
    # triggers the build workflow (dashboard attempt 2026-12-29,
    # issue #4 closed, recreated by owner as #5).
    status, issues = api(
        "GET", f"/repos/{REPO}/issues?state=all&per_page=50")
    if status == 200:
        for issue in issues:
            if issue.get("title") == spec["title"] and \
                    issue.get("user", {}).get("login") == "ohadiyy":
                bench["issue"] = issue["number"]
                _save_defs()
                return bench["issue"], False
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise RuntimeError(
            f"benchmark {bench['id']} has no ohadiyy-authored issue "
            "yet; create it once as the owner (title from "
            "benchmarks.json create_issue), then rerun. The runner "
            "will not create a bot issue that cannot pass the gate.")
    status, data = api("POST", f"/repos/{REPO}/issues",
                       {"title": spec["title"], "body": spec["body"]})
    if status != 201:
        raise RuntimeError(f"benchmark issue create HTTP {status}: "
                           f"{str(data)[:200]}")
    bench["issue"] = data["number"]
    _save_defs()
    print(f"created benchmark issue #{bench['issue']} for {bench['id']} "
          "(its opened event starts the build; not dispatching again)")
    return bench["issue"], True


def _save_defs():
    data = json.loads(DEFS.read_text())
    by_id = {b["id"]: b for b in _BENCHMARKS}
    for b in data["benchmarks"]:
        if b["id"] in by_id and by_id[b["id"]].get("issue"):
            b["issue"] = by_id[b["id"]]["issue"]
    DEFS.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")


_BENCHMARKS = []


def active_build_runs():
    status, data = api(
        "GET", f"/repos/{REPO}/actions/workflows/build.yml/runs"
               "?per_page=10")
    if status != 200:
        return []
    return [r for r in data.get("workflow_runs", [])
            if r["status"] in ("in_progress", "queued", "waiting")]


def dispatch(bench):
    """Dispatch one build run; refuse to overlap an active build."""
    active = active_build_runs()
    if active:
        raise RuntimeError(
            "another manager build run is active "
            f"({[r['id'] for r in active]}); benchmarks run "
            "sequentially, not dispatched on top")
    before = {r["id"] for r in _recent_runs()}
    issue, created = ensure_issue(bench)
    if not created:
        status, data = api(
            "POST",
            f"/repos/{REPO}/actions/workflows/build.yml/dispatches",
            {"ref": "main", "inputs": {"issue_number": str(issue)}})
        if status not in (201, 204):
            raise RuntimeError(f"dispatch HTTP {status}: {str(data)[:200]}")
    for _ in range(30):  # find the new run id
        time.sleep(5)
        for run in _recent_runs():
            if run["id"] not in before:
                print(f"dispatched {bench['id']}: issue #{issue}, "
                      f"run {run['id']}")
                return issue, run["id"]
    raise RuntimeError("build started but new run id not found in 150s")


def _recent_runs():
    status, data = api(
        "GET", f"/repos/{REPO}/actions/workflows/build.yml/runs"
               "?per_page=10")
    return data.get("workflow_runs", []) if status == 200 else []


def wait_run(run_id, poll_s=30):
    """Poll until completion. No builder time cap: this only observes."""
    while True:
        status, run = api("GET", f"/repos/{REPO}/actions/runs/{run_id}")
        if status != 200:
            raise RuntimeError(f"run status HTTP {status}")
        print(f"run {run_id}: {run['status']} {run.get('conclusion')}",
              flush=True)
        if run["status"] == "completed":
            return run
        time.sleep(poll_s)


def classify(run_id, issue, since_iso):
    """Pass/fail stage + requests + judge status from jobs + comments."""
    status, jobs = api("GET", f"/repos/{REPO}/actions/runs/{run_id}/jobs")
    job_state = {j["name"]: j.get("conclusion")
                 for j in jobs.get("jobs", [])} if status == 200 else {}
    stage = "publish"
    for name in ("resolve", "preflight", "build", "publish"):
        if job_state.get(name) not in (None, "success"):
            stage = {"resolve": "gate", "preflight": "preflight",
                     "build": "build/verify", "publish": "publish"}[name]
            break
    requests, judge, plan_type = None, "unknown", None
    status, comments = api(
        "GET", f"/repos/{REPO}/issues/{issue}/comments?per_page=50")
    if status == 200:
        for c in comments:
            if c["created_at"] < since_iso:
                continue
            body = c.get("body") or ""
            m = re.search(r"בקשות מודל: (\d+)", body)
            if m:
                requests = int(m.group(1))
            m = re.search(r"סוג פרויקט: \*\*([a-z-]+)\*\*", body)
            if m:
                plan_type = m.group(1)
            if "SKIPPED" in body or "דולג" in body:
                judge = "skipped"
            if "ציון" in body or "Visual score" in body:
                judge = "ran"
    passed = job_state.get("publish") == "success" and judge != "skipped"
    if job_state.get("publish") == "success" and judge == "skipped":
        stage = "judge-skipped-published"  # published unjudged; not a pass
    return {"result": "pass" if passed else "fail", "stage": stage,
            "jobs": job_state, "requests": requests,
            "judge": judge, "plan_type": plan_type}


def record(entry):
    data = json.loads(RESULTS.read_text())
    data["results"].append(entry)
    RESULTS.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    print("recorded:", json.dumps(entry, ensure_ascii=False))


def run_one(bench, wait=True):
    since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    issue, run_id = dispatch(bench)
    entry = {"benchmark": bench["id"], "issue": issue, "run_id": run_id,
             "date": since, "source": "benchmark.py"}
    if not wait:
        entry.update({"result": "dispatched", "stage": "running"})
        record(entry)
        return entry
    run = wait_run(run_id)
    entry.update(classify(run_id, issue, since))
    entry["run_conclusion"] = run.get("conclusion")
    record(entry)
    return entry


def main():
    global _BENCHMARKS
    _BENCHMARKS = load_defs()
    args = sys.argv[1:]
    if "--list" in args:
        for b in _BENCHMARKS:
            print(b["id"], "issue", b.get("issue"), "repo", b["repo"],
                  b.get("difficulty", ""))
        return 0
    if "--validate" in args:
        problems = validate_defs(_BENCHMARKS)
        print("benchmark definitions OK" if not problems else problems)
        return 0 if not problems else 1
    if "--record-manual" in args:
        entry = json.loads(args[args.index("--record-manual") + 1])
        entry.setdefault("source", "observed-run")
        entry.setdefault("date", datetime.now(timezone.utc)
                         .strftime("%Y-%m-%dT%H:%M:%SZ"))
        record(entry)
        return 0
    if "--run" in args:
        if not TOKEN:
            print("FAILED: GITHUB_TOKEN env missing")
            return 1
        which = args[args.index("--run") + 1]
        selected = _BENCHMARKS if which == "all" else \
            [b for b in _BENCHMARKS if b["id"] == which]
        if not selected:
            print(f"FAILED: unknown benchmark {which!r}")
            return 1
        wait = "--no-wait" not in args
        entries = [run_one(b, wait=wait) for b in selected]  # sequential
        print(json.dumps(entries, ensure_ascii=False, indent=1))
        return 0 if all(e["result"] in ("pass", "dispatched")
                        for e in entries) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
