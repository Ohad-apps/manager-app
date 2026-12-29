#!/usr/bin/env python3
"""Dry tests: spec gate, identity QA, truncation stitching. No quota."""
import os, sys
from pathlib import Path

os.environ.setdefault("NVIDIA_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build

spec = build.parse_json_gate(
    'prose {"name":"Coffee Timer","goal":"brew","core_feature":"timer",'
    '"features":["start"]} tail',
    ["name", "goal", "core_feature", "features"], "spec")
assert spec["name"] == "Coffee Timer"
try:
    build.parse_json_gate('{"name":"x"}', ["name", "goal"], "spec")
    raise AssertionError("gate should fail")
except ValueError:
    pass

good = ("<!doctype html><html><head><title>Coffee Timer</title>"
        '<meta name="viewport" content="width=device-width"></head>'
        "<body><h1>Coffee Timer</h1><button>Start timer</button>"
        "<script>let x=1;</script>" + "x" * 900 + "</body></html>")
assert build.qa_gate(good, spec) == [], build.qa_gate(good, spec)
wrong = good.replace("Coffee Timer", "Task List").replace("timer", "tasks")
assert any("identity" in p for p in build.qa_gate(wrong, spec))
assert any("placeholder" in p for p in build.qa_gate(good + "lorem ipsum", spec))
he = {**spec, "language": "he"}
assert any("rtl" in p for p in build.qa_gate(good, he))

# Legitimate JS undefined must pass (qa false positive, evolution-lab)
js_undefined = good.replace(
    "let x=1;",
    "let x; if (typeof x !== 'undefined' && x !== undefined) x = 1;")
assert build.qa_gate(js_undefined, spec) == [], build.qa_gate(js_undefined, spec)
# Visible rendered undefined must fail
for visible in ("<p>undefined</p>",
                "<script>el.textContent = 'undefined';</script>",
                "<h2>Score: undefined</h2>"):
    bad = good.replace("</body>", visible + "</body>")
    assert any("undefined" in p for p in build.qa_gate(bad, spec)), visible
bad_title = good.replace("<title>Coffee Timer</title>",
                         "<title>Coffee Timer undefined</title>")
assert any("undefined" in p for p in build.qa_gate(bad_title, spec))

# Truncation: mock continuation, stitch, no restart
calls = []
build.call_model = lambda system, user, max_tokens=800, images=None: \
    calls.append(user) or "</body></html>"
stitched = build.continue_html(good.replace("</body></html>", ""))
assert stitched.endswith("</html>") and len(calls) == 1
assert build.is_complete_html(stitched)
print("pipeline tests OK")

# Locked ids from designer mockup (evolution-lab 2026-12-29: builder JS
# referenced 15 ids absent from its own HTML, repairs never closed the gap)
mockup = ('<canvas id="simCanvas"></canvas><button id="pauseBtn">x</button>'
          '<div id="statsChart"></div><span id="pauseBtn"></span>')
assert build.extract_ids(mockup) == ["simCanvas", "pauseBtn", "statsChart"]
locked = build.extract_ids(mockup)
wired = good.replace(
    "<button>Start timer</button>",
    '<canvas id="simCanvas"></canvas><button id="pauseBtn">Start timer</button>'
    '<div id="statsChart"></div>').replace(
    "let x=1;",
    "document.getElementById('pauseBtn');"
    "document.querySelector('#simCanvas');")
assert build.qa_gate(wired, spec, locked) == [], build.qa_gate(wired, spec, locked)
# JS inventing an id with no element: fail immediately, exact list named
invented = wired.replace("querySelector('#simCanvas')",
                         "querySelector('#infoPanel')")
probs = build.qa_gate(invented, spec, locked)
assert any("missing element ids" in p and "infoPanel" in p for p in probs), probs
# New element allowed when added to HTML in same output
added = invented.replace("</body>", '<div id="infoPanel"></div></body>')
assert build.qa_gate(added, spec, locked) == [], build.qa_gate(added, spec, locked)
# Duplicate ids fail
dupe = wired.replace("</body>", '<div id="pauseBtn"></div></body>')
assert any("duplicate" in p for p in build.qa_gate(dupe, spec, locked))
print("locked-id tests OK")
