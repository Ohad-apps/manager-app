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
# Publish policy (owner 2026-12-29 evening): judge skipped (503) =
# publish anyway, marked unjudged; never reported as passed.
pub = (Path(__file__).resolve().parent / "publish.py").read_text()
assert "publish held" not in pub
assert "skipped-503-unjudged" in pub
assert "update_gallery(dest, task, is_apk, unjudged)" in pub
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

# Visual judge 503 ladder: on safety-screening 503 retry smaller JPEGs
# (720/q72 -> 480/q58 -> 320/q45), one HTTP try per variant, sizes
# logged/recorded; non-503 does not shrink; all-503 still raises
# (caller marks SKIPPED, never passed).
import tempfile
assert build.JUDGE_IMAGE_VARIANTS == ((720, 72), (480, 58), (320, 45))
assert build.is_judge_503(RuntimeError("NVIDIA HTTP 503: safety"))
assert not build.is_judge_503(RuntimeError("NVIDIA HTTP 429: slow down"))
assert not build.is_judge_503(RuntimeError("error 15030"))
_real_call_model, _real_encoder = build.call_model, build.judge_image_data_uri


def _fake_encoder(path, max_width, quality):
    return (f"data:image/jpeg;base64,fake{max_width}q{quality}",
            {"path": str(path), "format": "jpeg", "width": max_width,
             "height": max_width // 2, "bytes": max_width * 10,
             "max_width": max_width, "quality": quality})


try:
    build.judge_image_data_uri = _fake_encoder
    with tempfile.TemporaryDirectory() as td:
        shots = []
        for name in ("iphone.png", "desktop.png", "mockup.png"):
            p = Path(td) / name
            p.write_bytes(b"x")
            shots.append(p)
        calls = []

        def flaky(system, user, max_tokens=800, images=None, **kw):
            calls.append((user, list(images or []), kw))
            if len(calls) < 3:
                raise RuntimeError("NVIDIA HTTP 503: safety screening")
            return '{"score":8,"defects":[],"critique":"ok"}'

        build.call_model = flaky
        probs, verdict = build.visual_judge(
            spec, {}, shots[:2], [], shots[2])
        assert probs == [] and verdict["score"] == 8
        # Every rung sent all 3 images (2 shots + mockup), shrinking.
        assert [c[1][0] for c in calls] == [
            "data:image/jpeg;base64,fake720q72",
            "data:image/jpeg;base64,fake480q58",
            "data:image/jpeg;base64,fake320q45"], calls
        assert all(len(c[1]) == 3 for c in calls)
        assert all(c[2].get("max_http_retries") == 1 for c in calls)
        assert verdict["image_variant"]["max_width"] == 320
        assert verdict["judge_model"] == build.JUDGE_MODELS[0]
        assert verdict["judge_fallback_used"] is False
        assert [a["max_width"] for a in verdict["image_attempts"]] == \
            [720, 480, 320]
        assert "downscaled" in calls[-1][0]  # judge told, no sharpness ding

        # All models/rungs 503: raises naming variants, 3 ladder + 1 fallback.
        calls.clear()

        def always_503(system, user, max_tokens=800, images=None, **kw):
            calls.append(images)
            raise RuntimeError("NVIDIA HTTP 503: safety screening")

        build.call_model = always_503
        try:
            build.visual_judge(spec, {}, shots[:2], [], shots[2])
            raise AssertionError("all-503 judge should raise")
        except RuntimeError as e:
            assert "720px/q72" in str(e) and "320px/q45" in str(e), e
            assert build.JUDGE_MODELS[1] in str(e), e
            assert len(calls) == 4

        # Non-503: no shrink retry, original error surfaces at once.
        calls.clear()

        def boom(system, user, max_tokens=800, images=None, **kw):
            calls.append(images)
            raise RuntimeError("NVIDIA HTTP 500: boom")

        build.call_model = boom
        try:
            build.visual_judge(spec, {}, shots[:2], [])
            raise AssertionError("500 judge should raise")
        except RuntimeError as e:
            assert "500" in str(e) and len(calls) == 1
finally:
    build.call_model, build.judge_image_data_uri = \
        _real_call_model, _real_encoder
print("visual judge 503 ladder tests OK")

# Real JPEG encoder (when Pillow is present): width capped per variant,
# byte size strictly shrinks down the ladder on a noisy screenshot.
try:
    from PIL import Image
except Exception:
    print("Pillow unavailable; judge encoder test skipped")
else:
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "desktop.png"
        Image.effect_noise((1280, 800), 60).convert("RGB").save(src)
        sizes = []
        for max_w, quality in build.JUDGE_IMAGE_VARIANTS:
            uri, info = build.judge_image_data_uri(src, max_w, quality)
            assert uri.startswith("data:image/jpeg;base64,")
            assert info["format"] == "jpeg" and info["width"] == max_w
            assert info["orig_width"] == 1280 and info["bytes"] > 0
            sizes.append(info["bytes"])
        assert sizes[0] > sizes[1] > sizes[2], sizes
    print("judge JPEG encoder tests OK")

# Deterministic layout checks (pure, fake bounding boxes): overlap /
# clipped / cut-off fire on real breakage only, guards stay quiet.
def _box(idx, tag, text, x, y, w, h, **kw):
    d = {"idx": idx, "tag": tag, "text": text, "x": x, "y": y,
         "width": w, "height": h, "scrollWidth": w, "clientWidth": w,
         "scrollHeight": h, "clientHeight": h, "overflowX": "visible",
         "overflowY": "visible", "textOverflow": "clip",
         "position": "static", "display": "block",
         "visibility": "visible", "opacity": 1,
         "pointerEvents": "auto", "scrollableAncestor": False,
         "clippedAncestor": False, "ancestors": [], "role": "",
         "viewportWidth": 390, "viewportHeight": 844}
    d.update(kw)
    return d


clean = [_box(0, "h1", "Timer", 16, 16, 200, 40),
         _box(1, "button", "Start", 16, 80, 120, 44)]
assert build.layout_problems(clean) == []
over = [_box(0, "h2", "Stats", 16, 16, 200, 40),
        _box(1, "button", "Pause", 16, 20, 200, 40)]
probs = build.layout_problems(over)
assert len(probs) == 1 and "overlapping elements" in probs[0], probs
assert build.html_defect(probs)  # CSS defect -> pass-1 repair routing
nested = [_box(0, "button", "Pause", 16, 16, 200, 44),
          _box(1, "h3", "Pause", 16, 16, 200, 44, ancestors=[0])]
assert build.layout_problems(nested) == []
fixed = [_box(0, "h2", "Stats", 16, 16, 200, 40),
         _box(1, "button", "+", 16, 16, 200, 40, position="fixed")]
assert build.layout_problems(fixed) == []
slight = [_box(0, "h2", "Stats", 16, 16, 200, 40),
          _box(1, "button", "Pause", 16, 52, 200, 40)]  # 10% overlap
assert build.layout_problems(slight) == []
clipped = [_box(0, "button", "Very long label text", 16, 16, 120, 44,
                scrollWidth=240, clientWidth=120, overflowX="hidden")]
probs = build.layout_problems(clipped)
assert len(probs) == 1 and "clipped text" in probs[0], probs
assert build.html_defect(probs)
ellipsis = [dict(clipped[0], textOverflow="ellipsis")]
assert build.layout_problems(ellipsis) == []
visible_over = [dict(clipped[0], overflowX="visible")]
assert build.layout_problems(visible_over) == []
cut = [_box(0, "button", "Start", 300, 16, 140, 44)]  # right=440 > 390
probs = build.layout_problems(cut)
assert len(probs) == 1 and "cut off horizontally" in probs[0], probs
assert build.html_defect(probs)
offscreen = [_box(0, "button", "Menu", 500, 16, 140, 44)]  # drawer
assert build.layout_problems(offscreen) == []
carousel = [dict(cut[0], scrollableAncestor=True)]
assert build.layout_problems(carousel) == []
clipped_anc = [dict(cut[0], clippedAncestor=True)]
assert build.layout_problems(clipped_anc) == []
print("deterministic layout-check tests OK")


# Multi-file split contract + APK gates + judge model list
files = build.split_files(
    "<html><head><title>x</title><style>body{color:red}h1{margin:0}</style>"
    "</head><body><h1 id='a'>hi</h1></body></html>",
    "document.getElementById('a').textContent='yo'; console.log('ready');")
assert set(files) == {"index.html", "style.css", "app.js"}
assert build.multifile_problems(files) == [], build.multifile_problems(files)
assert "color:red" in files["style.css"] and "<style" not in files["index.html"]
assert build.JUDGE_MODELS[0] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
assert len(build.JUDGE_MODELS) >= 2
import apk as apkmod
good_kt = ("package app.manager.generated\n"
           "class MainActivity : android.app.Activity() { }")
assert apkmod.kotlin_problems(good_kt) == []
assert apkmod.kotlin_problems("class Foo {}")
assert apkmod.extract_kotlin("```kotlin\n" + good_kt + "\n```") == good_kt
pf = apkmod.project_files("Test", good_kt)
assert "app/build.gradle" in pf and ".github/workflows/build-apk.yml" in pf
import github_app
assert github_app.resolve_publish_token("pat-x")[1] == "PAT fallback"
print("multifile/apk/judge/github-app tests OK")

# Model switch (owner 2026-12-30): Ultra primary high thinking,
# visible sticky fallback to 3.5 Super on failure; vision stays Super.
assert build.PRIMARY_MODEL == "nvidia/nemotron-3-ultra-550b-a55b"
assert build.MODEL == build.PRIMARY_MODEL
assert build.FALLBACK_MODEL == "nvidia/nemotron-3.5-super-vl-120b-a12b"
assert build.VISION_MODEL == build.FALLBACK_MODEL
assert build.HIGH_REASONING_BUDGET == 8192
import importlib; importlib.reload(build)  # earlier mocks replaced call_model
_real_once, _real_record = build._call_model_once, build.record_error
try:
    seen = []
    def flaky_once(system, user, max_tokens=800, images=None,
                   max_http_retries=6, thinking=True, label="", model=None):
        seen.append((model, thinking, label))
        if model == build.PRIMARY_MODEL:
            raise RuntimeError("NVIDIA HTTP 502: upstream")
        return "fallback-ok"
    build._call_model_once = flaky_once
    build.record_error = lambda *a: seen.append(("recorded", a[1]))
    build.MODEL_FALLBACK.update({"active": False, "events": []})
    assert build.call_model("s", "u", 20000, thinking=True,
                            label="planner") == "fallback-ok"
    assert build.MODEL_FALLBACK["active"] is True
    assert build.MODEL_FALLBACK["events"][0]["label"] == "planner"
    # Sticky: next text call goes straight to Super, no Ultra retry.
    assert build.call_model("s", "u", label="researcher") == "fallback-ok"
    assert [x[0] for x in seen if x[0] != "recorded"] == [
        build.PRIMARY_MODEL, build.FALLBACK_MODEL, build.FALLBACK_MODEL]
    assert all(x[1] is True for x in seen if x[0] != "recorded")
    # Explicit vision model never reroutes through text fallback.
    seen.clear()
    assert build.call_model("s", "u", images=["data:x"], thinking=False,
                            label="visual-judge",
                            model=build.JUDGE_MODELS[0]) == "fallback-ok"
    assert seen == [(build.JUDGE_MODELS[0], False, "visual-judge")]
finally:
    build._call_model_once, build.record_error = _real_once, _real_record
    build.MODEL_FALLBACK.update({"active": False, "events": []})
print("ultra primary + visible super fallback tests OK")

# No lessons for the builder (owner 2026-12-31): registry is a record
# only; nothing from it may enter a builder prompt/context.
_src = (build.ROOT / "scripts" / "build.py").read_text()
assert "def lessons" not in _src
assert "lessons()" not in _src
assert "context/lessons.md" not in _src
assert "Lessons:" not in _src
assert not hasattr(build, "lessons")
print("no-lessons-injection tests OK")

# Builder + critic only (owner 2026-12-31): no internal planner/
# researcher/designer/tester agents; plan/spec from the issue itself.
assert build.AGENTS == ["lead", "critic"]
for _gone in ('label="planner"', 'label="researcher"', 'label="designer"',
              'mark("researcher"', 'mark("designer"', 'mark("tester"',
              "context/packet.md", "context/mockup.html"):
    assert _gone not in _src, _gone
_plan, _spec = build.issue_plan_spec(
    "[manager] משחק מכוניות", "Type: game-web\n- המכונית זזה עם החצים\n- יש ניקוד",
    "game-web", "משחק מכוניות")
assert _plan["project_type"] == "game-web"
assert _spec["language"] == "he"
assert any("חצים" in t for t in _spec["acceptance_tests"])
_plan2, _ = build.issue_plan_spec("[manager] rust game", "", None, "rust game")
assert _plan2["project_type"] == "rust"  # stub, never silently web
_plan3, _ = build.issue_plan_spec("[manager] אתר", "Type: android-apk", "android-apk", "אתר")
assert _plan3["project_type"] == "android-apk"
print("builder+critic-only tests OK")
