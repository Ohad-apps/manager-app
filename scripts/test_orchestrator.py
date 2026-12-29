#!/usr/bin/env python3
"""Dry tests: orchestrator plan schema, type stub, rate bucket,
benchmark definitions. No quota, no network."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as orch
import benchmark as bench

GOOD = {
    "project_type": "web", "genre_skill": "dashboard",
    "acceptance_tests": ["clicking a habit marks it done for today",
                         "daily percent updates after a click",
                         "weekly chart bars change after marking",
                         "reset button clears the week"],
    "implementation_order": ["state + storage", "render habits",
                             "wire buttons", "chart + reset"],
    "risks": ["chart ids must match HTML"],
    "estimated_requests": 12,
    "rationale": "small Hebrew RTL dashboard, browser only",
}
assert orch.validate_plan(GOOD, "web") == []
assert orch.pipeline_for("web") == "web"
assert orch.pipeline_for("game-web") == "web"
for stub in ("android-apk", "rust", "godot", "unknown"):
    assert orch.pipeline_for(stub) is None, stub
# APK only on explicit owner choice
assert orch.pipeline_for("android-apk", "android-apk") == "android-apk"
assert orch.pipeline_for("android-apk", "web") is None

# Invalid plans are named exactly, never silently fixed
for bad, needle in [
        ({**GOOD, "project_type": "native"}, "project_type"),
        ({**GOOD, "genre_skill": "blockchain"}, "genre_skill"),
        ({**GOOD, "acceptance_tests": ["only one test here"]},
         "acceptance_tests"),
        ({**GOOD, "acceptance_tests": ["x"] * 8}, "acceptance_tests"),
        ({**GOOD, "implementation_order": ["one"]},
         "implementation_order"),
        ({**GOOD, "estimated_requests": 0}, "estimated_requests"),
        ({**GOOD, "estimated_requests": "nine"}, "estimated_requests"),
        ({k: v for k, v in GOOD.items() if k != "risks"}, "risks"),
        ("not a dict", "not a JSON object")]:
    probs = orch.validate_plan(bad)
    assert any(needle in p for p in probs), (bad, probs)
# Multi-file contract: index.html+style.css+app.js allowed;
# bundler/framework stacks rejected
leak = {**GOOD, "implementation_order": ["create style.css", "wire app.js"]}
assert orch.validate_plan(leak) == [], orch.validate_plan(leak)
fw = {**GOOD, "implementation_order": ["scaffold React app", "wire state"]}
assert any("unsupported stack" in p for p in orch.validate_plan(fw))
neg = {**GOOD,
       "rationale": "single HTML file, no separate style.css or app.js",
       "risks": ["plan assuming separate style.css would fail"]}
assert orch.validate_plan(neg) == [], orch.validate_plan(neg)
# Null genre + empty risks are valid
assert orch.validate_plan({**GOOD, "genre_skill": None, "risks": []}) == []

# Explicit Type constraint: an android request planned as web is invalid
assert orch.explicit_type("", "Type: website\nDestination: x") == "web"
assert orch.explicit_type("", "Type: android-apk\n") == "android-apk"
assert orch.explicit_type("", "Type: rust\n") == "rust"
assert orch.explicit_type("", "Type: godot\n") == "godot"
assert orch.explicit_type("", "Type: quantum\n") == "unknown"
assert orch.explicit_type("", "no type line") is None
probs = orch.validate_plan(GOOD, explicit="android-apk")
assert any("contradicts explicit" in p for p in probs), probs
stub_plan = {**GOOD, "project_type": "android-apk", "genre_skill": None}
assert orch.validate_plan(stub_plan, "android-apk") == []

# Comments carry type/skill/acceptance; stub asks, never builds as web
c = orch.plan_comment(GOOD)
assert "web" in c and "dashboard" in c and "clicking a habit" in c
assert "40" in c
sc = orch.stub_comment(stub_plan)
assert "android-apk" in sc and "לא בניתי את זה כאתר" in sc
uc = orch.stub_comment({**GOOD, "project_type": "unknown"})
assert "לא מנחש" in uc
print("plan schema + stub tests OK")

# --- Token bucket with a fake clock ---
now = [1000.0]
bucket = orch.TokenBucket(capacity=2, refill_per_minute=38,
                          clock=lambda: now[0],
                          sleep=lambda s: now.__setitem__(0, now[0] + s))
assert bucket.limit_rpm == 40
# Burst: the parallel researcher+designer pair is admitted instantly
assert bucket.try_acquire()[0] and bucket.try_acquire()[0]
ok, wait = bucket.try_acquire()
assert not ok and 1.5 < wait < 1.65, wait  # 60/38 = 1.579s per token
# acquire() queues and is admitted after ~1.58s of fake time
waited = bucket.acquire("test")
assert 1.5 < waited < 1.65, waited
# Sustained rate: simulate 10 minutes of greedy admissions, verify no
# 60s window ever contains more than 40 admissions.
bucket2 = orch.TokenBucket(capacity=2, refill_per_minute=38,
                           clock=lambda: now[0],
                           sleep=lambda s: now.__setitem__(0, now[0] + s))
stamps = []
start = now[0]
while now[0] - start < 600:
    bucket2.acquire()
    stamps.append(now[0])
for t in stamps:
    in_window = sum(1 for x in stamps if t - 60 < x <= t)
    assert in_window <= 40, (t, in_window)
assert 370 <= len(stamps) <= 390, len(stamps)  # ~38/min sustained + burst
snap = bucket2.snapshot()
assert snap["limit_rpm"] == 40 and snap["admitted"] == len(stamps)
print(f"rate bucket tests OK ({len(stamps)} admissions/10min, "
      "max 40 in any 60s window)")

# Thread safety: parallel acquirers all get admitted, count is exact
real = orch.TokenBucket(capacity=4, refill_per_minute=6000)
threads = [threading.Thread(target=real.acquire) for _ in range(20)]
[t.start() for t in threads]
[t.join(timeout=10) for t in threads]
assert real.snapshot()["admitted"] == 20
print("rate bucket thread tests OK")

# --- Benchmark definitions ---
problems = bench.validate_defs()
assert problems == [], problems
defs = bench.load_defs()
assert [b["id"] for b in defs] == ["evolution", "city", "dashboard", "hebrew-complex"]
assert defs[0]["issue"] == 1 and defs[1]["issue"] == 3
assert defs[2]["repo"] == "benchmark-dashboard"
assert all(len(b["acceptance"]) >= 5 for b in defs)
# Broken definitions are caught deterministically
bad = [{"id": "x", "repo": "r", "kind": "k", "acceptance": ["a"]}]
assert bench.validate_defs(bad)
print("benchmark definition tests OK")
# Registry merge on concurrent append (mid-build platform push)
remote = {"errors": [{"id": "E-001", "error": "a"},
                     {"id": "E-002", "error": "platform"}]}
local = {"errors": [{"id": "E-001", "error": "a"},
                    {"id": "E-002", "error": "build failure"}]}
merged = orch.merge_errors(local, remote)
assert [e["error"] for e in merged["errors"]] == \
    ["a", "platform", "build failure"]
assert merged["errors"][2]["id"] == "E-003"
assert orch.merge_errors(remote, remote) == remote
print("registry merge tests OK")
print("orchestrator tests OK")
