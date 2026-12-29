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

# Function gate (evolution-lab run 52485139532: ids locked, builder then
# invented function names inspectorClose / randomDNA, repair added new ones)
def with_js(js, extra=""):
    return good.replace("let x=1;", js).replace(
        "</body>", extra + "</body>")

# Defined functions pass: declaration, const arrow, assignment, class
ok_js = with_js(
    "function startTimer(){ return 1; }"
    "const tick = () => startTimer();"
    "let helper = function(){ return tick(); };"
    "class Sim { step(){ return helper(); } }"
    "const sim = new Sim(); sim.step(); startTimer();")
assert build.qa_gate(ok_js, spec) == [], build.qa_gate(ok_js, spec)
assert build.undefined_function_calls(ok_js) == []
# Undefined call fails with the exact name
bad_js = with_js("function startTimer(){} startTimer(); randomDNA();")
probs = build.qa_gate(bad_js, spec)
assert any("undefined functions" in p and "randomDNA" in p
           for p in probs), probs
assert build.undefined_function_calls(bad_js) == ["randomDNA"]
# Undefined inline handler fails too (inspectorClose lived in onclick)
bad_handler = with_js("let y=2;",
                      '<button onclick="inspectorClose()">x</button>')
assert build.undefined_function_calls(bad_handler) == ["inspectorClose"]
probs = build.qa_gate(bad_handler, spec)
assert any("inspectorClose" in p for p in probs), probs
# Defining it fixes the handler
fixed_handler = with_js("function inspectorClose(){}",
                        '<button onclick="inspectorClose()">x</button>')
assert build.undefined_function_calls(fixed_handler) == []
# Builtins and method calls pass
builtin_js = with_js(
    "const n = parseInt('3', 10); setTimeout(() => alert(n), 10);"
    "document.getElementById('x'); Math.max(1, 2);"
    "const arr = [1,2]; arr.forEach(v => console.log(v));"
    "requestAnimationFrame(() => {}); fetch('/x').then(r => r.json());")
assert build.undefined_function_calls(builtin_js) == [], \
    build.undefined_function_calls(builtin_js)
# Declared variables / parameters called as callbacks pass
cb_js = with_js(
    "function run(cb){ cb(); } const myCb = () => 1; run(myCb);"
    "function withParam(handler){ handler(); }")
assert build.undefined_function_calls(cb_js) == [], \
    build.undefined_function_calls(cb_js)
# Strings/comments mentioning calls are not calls
noise_js = with_js(
    "const s = 'randomDNA()'; // inspectorClose()\n"
    "const t = `value ${parseInt('2')}`;")
assert build.undefined_function_calls(noise_js) == [], \
    build.undefined_function_calls(noise_js)
print("function-gate tests OK")

# No skeleton (owner 2026-12-29): builder writes the FULL file; mockup
# is reference only. Locked ids are a contract: JS refs must exist as
# elements in the builder's own HTML (new element + ref together = OK).
mockup = ('<!doctype html><html><head><title>Coffee Timer</title>'
        '<meta name="viewport" content="width=device-width"></head>'
        '<body><h1>Coffee Timer</h1><canvas id="simCanvas"></canvas>'
        '<button id="pauseBtn">Pause</button><span id="statPop">0</span>'
        '<div id="statsChart"></div>' + 'x' * 900 + '</body></html>')
locked = build.extract_ids(mockup)
full = mockup.replace('</body>',
    "<script>function tick(){document.getElementById('statPop')"
    ".textContent='1';}document.getElementById('pauseBtn')"
    ".onclick=tick;tick();</script></body>")
assert build.qa_gate(full, spec, locked) == [], build.qa_gate(full, spec, locked)
# New element added to HTML in same output passes
full_new = full.replace('</body>',
    '<div id="extraPanel"></div><script>document.getElementById('
    "'extraPanel');</script></body>")
assert not any("missing element ids" in p
               for p in build.qa_gate(full_new, spec, locked))
# JS inventing an id without the element fails, exact name
bad = full.replace('</body>',
    "<script>document.getElementById('nope');</script></body>")
assert any("missing element ids" in p and "nope" in p
           for p in build.qa_gate(bad, spec, locked))
# Syntax gate: broken JS fails statically (node), valid passes
broken = full.replace('</body>',
    "<script>function tick( { return 1; }</script></body>")
probs = build.qa_gate(broken, spec, locked)
assert any("syntax" in p for p in probs), probs
print("full-file + locked-id + syntax tests OK")
fixed = build.fix_mockup("<html><head></head><body>x</body></html>",
                           {"name": "מעבדת אבולוציה", "language": "he"})
assert 'name="viewport"' in fixed and "<title>מעבדת אבולוציה</title>" in fixed
assert 'dir="rtl"' in fixed
print("fix-mockup tests OK")
dyn = full.replace('</body>',
    "<script>const t=document.createElement('div');t.id='evo-toast';"
    "document.body.appendChild(t);"
    "document.getElementById('evo-toast');</script></body>")
assert not any("missing element ids" in p for p in
               build.qa_gate(dyn, spec, locked))
print("dynamic-id tests OK")
# Publish policy: judge skipped holds new repos too (source check)
pub = (Path(__file__).resolve().parent / "publish.py").read_text()
assert "ALLOW_UNJUDGED_PUBLISH" in pub
assert "existing_app" not in pub.split("unjudged_approved")[1].split("html =")[0]
print("unjudged-publish policy tests OK")

# Two-pass builder (owner 2026-12-29): pass1 HTML/CSS only validated,
# pass2 JS only, pipeline assembles; repairs JS-only unless HTML defect.
p1 = mockup  # static, locked ids, no JS
assert build.pass1_problems(p1, spec, locked) == [], \
    build.pass1_problems(p1, spec, locked)
p1_js = p1.replace("</body>", "<script>let a=1;</script></body>")
assert any("JavaScript" in x for x in build.pass1_problems(p1_js, spec, locked))
p1_handler = p1.replace("<button", '<button onclick="tick()"')
assert any("handlers" in x for x in build.pass1_problems(p1_handler, spec, locked))
p1_missing = p1.replace(' id="statsChart"', "")
assert any("missing locked" in x and "statsChart" in x
           for x in build.pass1_problems(p1_missing, spec, locked))
js = build.extract_js("```js\nfunction tick(){}\ntick();\n```")
assert js.startswith("function tick")
assembled = build.assemble(p1_js, js)
assert assembled.count("<script>") == 1 and "let a=1" not in assembled
assert build.qa_gate(assembled, spec, locked) == [], \
    build.qa_gate(assembled, spec, locked)
assert build.html_defect(["pass1 HTML missing locked mockup ids: ['x']"])
assert build.html_defect(["no control visible in the mobile first viewport"])
assert not build.html_defect(["JS calls undefined functions: ['draw']"])
assert not build.html_defect(["canvas #simCanvas is blank/near-empty"])
print("two-pass builder tests OK")
assert build.js_incomplete("function tick(){ if (x) {")
assert not build.js_incomplete("function tick(){ return '}'; } tick();")
build.call_model = lambda system, user, max_tokens=800, images=None: "} }"
assert build.continue_js("function tick(){ if (x) {").endswith("} }")
print("js continuation tests OK")
