#!/usr/bin/env python3
"""Manager pipeline: one lead builder, helpers around it.

Proven patterns (Appcreator / AI City / chat3d + research):
- Canonical task object (spec JSON) between agents, validated at each gate.
- Identity QA: app must contain requested name/core feature; existing-repo
  upgrade pins identity, smallest-diff, never replaces the product.
- Truncated HTML: continue from cut point (bounded), never restart.
- Streaming reasoning to log (counted as input = alive), 120s silence
  watchdog, NO hard total time cap, bounded repair rounds (max 2).
- Life-probe before build; 429/503 backoff visible, 40 RPM pacing,
  requests counted in status. Critic 503 = SKIPPED, never passed;
  advisory only, never vetoes (publish holds only existing-repo upgrade
  when critic skipped).
- Bot commits [skip ci] + fetch/rebase retry (concurrent push safety);
  Pages deploy dispatched explicitly (GITHUB_TOKEN events don't trigger).
- Builder output whitelisted to app files; platform files protected.
- Keyless APIs only, never invent data, sample-data fallback + finish.
"""
import base64, json, os, re, subprocess, sys, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from destination import parse_destination, describe, resolve_effective
import attachments as att

ROOT = Path(__file__).resolve().parent.parent
MODEL = os.environ.get("MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
API_KEY = os.environ.get("NVIDIA_API_KEY", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "Ohad-apps/manager-app")
ISSUE = os.environ.get("ISSUE_NUMBER", "")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")
EXTRA = os.environ.get("EXTRA_INSTRUCTION", "").strip()
AGENTS = ["researcher", "designer", "lead", "tester", "critic"]
REQUESTS = {"count": 0, "last": 0.0}
_PACE_LOCK = threading.Lock()
SILENCE_WATCHDOG_S = 120


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit(paths, message):
    """Bot commit with loop guard + fetch/rebase retry (concurrent pushes)."""
    git("add", *paths)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("-c", "user.name=github-actions[bot]",
        "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "-m", message + " [skip ci]")
    for attempt in range(3):
        if git("push").returncode == 0:
            return
        git("fetch", "origin", "main")
        git("rebase", "origin/main")
    print("push failed after rebase retries")


def set_status(task, states):
    data = {"updated": now(), "issue": int(ISSUE) if ISSUE.isdigit() else None,
            "task": task, "requests": REQUESTS["count"],
            "agents": {a: {"state": states.get(a, ("idle", ""))[0],
                           "note": states.get(a, ("idle", ""))[1]} for a in AGENTS}}
    (ROOT / "status.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
    commit(["status.json"], f"status: {task[:60]}")


def record_error(project, category, error, cause, fix, check):
    path = ROOT / "registry" / "errors.json"
    data = json.loads(path.read_text())
    for e in data["errors"]:
        if e["error"] == error:
            e["count"] += 1
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
            return
    data["errors"].append({
        "id": f"E-{len(data['errors']) + 1:03d}", "project": project,
        "category": category, "error": error, "cause": cause, "fix": fix,
        "check": check, "count": 1, "date": now()[:10]})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))


def comment(body):
    if not (GH_TOKEN and ISSUE):
        print("comment skipped (no token/issue):", body[:200])
        return
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/issues/{ISSUE}/comments",
        data=json.dumps({"body": body}).encode(), method="POST",
        headers={"Authorization": f"Bearer {GH_TOKEN}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        print("comment failed:", e)


def _pace():
    """40 RPM free-tier pacing: >=1.6s between model requests (thread-safe,
    researcher+designer run in parallel)."""
    with _PACE_LOCK:
        wait = 1.6 - (time.time() - REQUESTS["last"])
        if wait > 0:
            time.sleep(wait)
        REQUESTS["last"] = time.time()
        REQUESTS["count"] += 1


def call_model(system, user, max_tokens=800, images=None, max_http_retries=6):
    """Streaming call, thinking OFF (reasoning ate tiny budgets and returned
    empty content, run 52367831876). Empty content retries with a larger
    budget + direct-answer instruction; then a visible error. No fallback
    to another model."""
    if not API_KEY:
        raise RuntimeError("NVIDIA_API_KEY secret is missing")
    content = ([{"type": "text", "text": user}] +
               [{"type": "image_url", "image_url": {"url": u}} for u in images]
               if images else user)
    budget = max(int(max_tokens), 256)
    last_err = None
    empty_tries = 0
    for attempt in range(max_http_retries):
        payload = {"model": MODEL, "temperature": 0.4, "max_tokens": budget,
                   "stream": True,
                   "chat_template_kwargs": {"enable_thinking": False},
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": content}]}
        _pace()
        req = urllib.request.Request(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Authorization": f"Bearer {API_KEY}",
                     "Content-Type": "application/json"})
        try:
            out, reasoning, finish = [], [], None
            with urllib.request.urlopen(req, timeout=SILENCE_WATCHDOG_S) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        choice = json.loads(data)["choices"][0]
                    except Exception:
                        continue
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta", {}) or {}
                    msg = choice.get("message", {}) or {}
                    c = delta.get("content") or msg.get("content") or ""
                    rc = (delta.get("reasoning_content")
                          or msg.get("reasoning_content") or "")
                    if rc:
                        reasoning.append(rc)
                    if c:
                        print(c, end="", flush=True)
                        out.append(c)
            print()
            text = "".join(out)
            if text.strip():
                return text
            # Reasoning-only / empty: salvage only if reasoning itself
            # contains a complete usable artifact (JSON/HTML), else retry.
            rtext = "".join(reasoning)
            if ("<!doctype html" in rtext.lower() and "</html>" in rtext.lower()) or \
               (rtext.strip().startswith("{") and rtext.strip().endswith("}")):
                print("content empty; salvaged complete artifact from reasoning")
                return rtext
            empty_tries += 1
            last_err = RuntimeError(
                f"model {MODEL} returned empty content "
                f"(finish={finish}, reasoning_chars={len(rtext)}, "
                f"max_tokens={budget}, empty_try={empty_tries}/3)")
            print("EMPTY CONTENT, retrying:", last_err, flush=True)
            if empty_tries >= 3:
                raise last_err
            budget = min(budget * 2, 12000)
            system = system + " Answer directly with the final output only."
            continue
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            last_err = RuntimeError(f"NVIDIA HTTP {e.code}: {body}")
            if e.code in (429, 502, 503) and attempt < max_http_retries - 1:
                wait = int(e.headers.get("Retry-After") or (5 * (attempt + 1) ** 2))
                print(f"NVIDIA {e.code}, backoff {wait}s (attempt {attempt+1}/6, "
                      f"requests so far {REQUESTS['count']})", flush=True)
                time.sleep(min(wait, 90))
                continue
            raise last_err
    raise last_err


def parse_json_gate(text, required, gate):
    """Canonical task object handoff gate: strict JSON + required fields."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError(f"{gate}: no JSON object in model output")
    obj = json.loads(m.group(0))
    missing = [k for k in required if not obj.get(k)]
    if missing:
        raise ValueError(f"{gate}: missing fields {missing}")
    return obj


def json_stage(system, user, required, gate, max_tokens=900):
    text = call_model(system, user, max_tokens)
    try:
        return parse_json_gate(text, required, gate)
    except Exception as e:
        print(f"{gate} gate failed ({e}); one bounded JSON repair call")
        text = call_model("Fix this into valid JSON only, no prose. "
                          f"Required fields: {required}",
                          text[:4000], max_tokens)
        return parse_json_gate(text, required, gate)


def extract_html(text):
    m = re.search(r"```(?:html)?\s*(<!doctype html.*?)```", text, re.S | re.I)
    if m:
        return m.group(1).strip()
    i = (text or "").lower().find("<!doctype html")
    return text[i:].strip() if i >= 0 else ""


def is_complete_html(html):
    return "</html>" in (html or "").lower()


def continue_html(html):
    """Truncated output: continue from cut point, bounded, no restart."""
    for i in range(2):
        if is_complete_html(html):
            return html
        print(f"HTML truncated ({len(html)} bytes); continuation {i+1}/2")
        tail = html[-1500:]
        more = call_model(
            "Continue this HTML file exactly from the cut point. Output ONLY "
            "the continuation, no repetition, close all tags.",
            f"File ends with:\n{tail}", 4000)
        more = re.sub(r"^```(?:html)?|```$", "", more.strip(), flags=re.M)
        html += more
    return html


def extract_js_css(text):
    """Builder output in skeleton mode: optional ```css block + JS
    (```js block, <script> content, or raw JS). Returns (js, css)."""
    text = text or ""
    css = ""
    m = re.search(r"```css\s*(.*?)```", text, re.S | re.I)
    if m:
        css = m.group(1).strip()
        text = text.replace(m.group(0), "")
    m = re.search(r"```(?:js|javascript)?\s*(.*?)```", text, re.S | re.I)
    if m and ("function" in m.group(1) or "const" in m.group(1)
              or "let" in m.group(1) or "document" in m.group(1)):
        js = m.group(1).strip()
    else:
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", text, re.S | re.I)
        js = "\n".join(scripts).strip() if scripts else text.strip()
        js = re.sub(r"^```(?:js|javascript)?|```$", "", js, flags=re.M).strip()
    return js, css


def assemble_skeleton(mockup_html, js, css=""):
    """Skeleton-first assembly: designer mockup is the locked HTML/CSS
    skeleton, builder supplies ONLY JavaScript (+ optional CSS overrides).
    The builder cannot break layout or invent element ids, because it
    never rewrites the HTML (evolution-lab: whole-file rewrites invented
    15 ids, then undefined functions, repair after repair)."""
    html = re.sub(r"<script[^>]*>.*?</script>", "", mockup_html,
                  flags=re.S | re.I)
    if css:
        style = f"<style>/* builder overrides */\n{css}\n</style>"
        html = (html.replace("</head>", style + "</head>", 1)
                if "</head>" in html.lower() else style + html)
    safe_js = js.replace("</script", "<\\/script")
    script = f"<script>\n{safe_js}\n</script>"
    if "</body>" in html.lower():
        i = html.lower().rfind("</body>")
        html = html[:i] + script + html[i:]
    else:
        html += script + "</body></html>"
    if "<!doctype" not in html.lower():
        html = "<!doctype html>\n" + html
    return html


def fix_skeleton(html, spec):
    """Deterministic skeleton repairs the JS-only builder cannot make:
    viewport meta, <title> from spec name (identity), dir=rtl/lang for
    Hebrew. Designer output is good at layout, sloppy at boilerplate."""
    low = html.lower()
    if 'name="viewport"' not in low:
        meta = '<meta name="viewport" content="width=device-width, initial-scale=1">'
        html = (html.replace("</head>", meta + "</head>", 1)
                if "</head>" in low else meta + html)
        low = html.lower()
    if "<title>" not in low:
        title = f"<title>{spec.get('name', 'App')}</title>"
        html = (html.replace("</head>", title + "</head>", 1)
                if "</head>" in low else title + html)
        low = html.lower()
    if spec.get("language") == "he" and 'dir="rtl"' not in low:
        html = re.sub(r"<html([^>]*)>", r'<html\1 dir="rtl" lang="he">',
                      html, count=1, flags=re.I)
        if "<html" not in html.lower():
            html = '<html dir="rtl" lang="he">' + html
    return html


def js_syntax_problem(html):
    """Real JS syntax check with node --check when available (ubuntu
    runners ship node). Catches truncation/broken braces statically,
    before screenshot. Returns problem string or None."""
    import shutil, tempfile
    node = shutil.which("node")
    if not node:
        return None
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html or "",
                         re.S | re.I)
    if not scripts:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".js",
                                     delete=False) as f:
        f.write("\n".join(scripts))
        path = f.name
    try:
        r = subprocess.run([node, "--check", path], capture_output=True,
                           text=True, timeout=30)
        if r.returncode == 0:
            return None
        err = [ln for ln in (r.stderr or "").splitlines()
               if "Error" in ln or "error" in ln]
        return ("JS syntax error (node --check): "
                + (err[0].strip() if err else (r.stderr or "")[:200]))
    except Exception as e:
        print("node --check unavailable:", e)
        return None
    finally:
        os.unlink(path)


def continue_js(js):
    """Truncated JS: continue from cut point, bounded, no restart.
    Completeness = node --check passes (or braces balance)."""
    for i in range(2):
        probe = f"<script>{js}</script>"
        if js_syntax_problem(probe) is None:
            return js
        print(f"JS truncated/broken ({len(js)} bytes); continuation {i+1}/2")
        more = call_model(
            "Continue this JavaScript exactly from the cut point. Output "
            "ONLY the continuation, no repetition, close all braces.",
            f"JS ends with:\n{js[-1500:]}", 4000)
        more = re.sub(r"^```(?:js|javascript)?|```$", "", more.strip(),
                      flags=re.M)
        js += "\n" + more
    return js


def extract_ids(html):
    """Canonical element-id list from designer mockup (order preserved)."""
    seen, out = set(), []
    for i in re.findall(r'id=["\']([^"\']+)["\']', html or ""):
        if i not in seen:
            seen.add(i); out.append(i)
    return out


def js_id_refs(html):
    """Every element id the JS looks up: getElementById + querySelector('#x')."""
    refs = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", html or ""))
    refs |= set(re.findall(
        r"querySelector(?:All)?\(['\"]#([A-Za-z][\w-]*)['\"]\)", html or ""))
    return refs


JS_BUILTINS = {
    # Global functions / constructors a single-file app may call bare.
    "alert", "confirm", "prompt", "parseInt", "parseFloat", "isNaN",
    "isFinite", "encodeURIComponent", "decodeURIComponent", "encodeURI",
    "decodeURI", "eval", "atob", "btoa", "setTimeout", "setInterval",
    "clearTimeout", "clearInterval", "requestAnimationFrame",
    "cancelAnimationFrame", "queueMicrotask", "fetch", "structuredClone",
    "getComputedStyle", "matchMedia", "addEventListener",
    "removeEventListener", "dispatchEvent", "scrollTo", "scrollBy",
    "open", "close", "print", "postMessage",
    "Number", "String", "Boolean", "Array", "Object", "BigInt", "Symbol",
    "Date", "RegExp", "Error", "TypeError", "RangeError", "SyntaxError",
    "ReferenceError", "URIError", "EvalError", "Promise", "Map", "Set",
    "WeakMap", "WeakSet", "WeakRef", "Proxy", "Image", "Audio", "Option",
    "Worker", "Blob", "File", "URL", "URLSearchParams", "FormData",
    "Headers", "Request", "Response", "Event", "CustomEvent",
    "KeyboardEvent", "MouseEvent", "PointerEvent", "TouchEvent",
    "MutationObserver", "IntersectionObserver", "ResizeObserver",
    "AudioContext", "webkitAudioContext", "OfflineAudioContext",
    "Path2D", "DOMParser", "XMLSerializer", "FileReader",
    "AbortController", "TextEncoder", "TextDecoder", "DataView",
    "ArrayBuffer", "Uint8Array", "Uint16Array", "Uint32Array",
    "Int8Array", "Int16Array", "Int32Array", "Float32Array",
    "Float64Array", "Uint8ClampedArray", "CanvasGradient",
    "CanvasPattern", "MediaRecorder", "RTCPeerConnection", "WebSocket",
    "EventSource", "Notification", "SpeechSynthesisUtterance",
    "webkitSpeechRecognition", "SpeechRecognition", "IDBKeyRange",
    "BroadcastChannel", "MessageChannel", "PerformanceObserver",
    "CompressionStream", "DecompressionStream",
}
JS_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "typeof", "new",
    "delete", "void", "in", "of", "instanceof", "do", "else", "function",
    "class", "extends", "super", "this", "await", "yield", "case",
    "throw", "with", "async", "static", "get", "set", "constructor",
}


def _strip_js_noise(js):
    """Blank strings/comments/regex literals, keep template ${} code, so
    call scanning sees code only ('foo(' inside a string is not a call)."""
    out, i, n = [], 0, len(js)
    prev = ""  # last significant char emitted
    while i < n:
        c = js[i]
        two = js[i:i + 2]
        if two == "//":
            j = js.find("\n", i)
            i = n if j < 0 else j
            continue
        if two == "/*":
            j = js.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        if c in "'\"":
            i += 1
            while i < n and js[i] != c:
                i += 2 if js[i] == "\\" else 1
            i += 1
            out.append("''")
            prev = "'"
            continue
        if c == "`":
            i += 1
            out.append("``")
            while i < n:
                if js[i] == "\\":
                    i += 2
                elif js[i] == "`":
                    i += 1
                    break
                elif js[i:i + 2] == "${":
                    depth, j = 1, i + 2
                    while j < n and depth:
                        if js[j] == "{":
                            depth += 1
                        elif js[j] == "}":
                            depth -= 1
                        j += 1
                    out.append(" " + _strip_js_noise(js[i + 2:j - 1]) + " ")
                    i = j
                else:
                    i += 1
            prev = "`"
            continue
        if c == "/" and (not prev or prev in "(=,:[!&|?{};+-*%<>^~"):
            # Regex literal (division follows a value, regex follows an
            # operator/opener). Blank it so /foo(/ cannot fake a call.
            j, in_class = i + 1, False
            while j < n and js[j] != "\n":
                if js[j] == "\\":
                    j += 2
                    continue
                if js[j] == "[":
                    in_class = True
                elif js[j] == "]":
                    in_class = False
                elif js[j] == "/" and not in_class:
                    break
                j += 1
            if j < n and js[j] == "/":
                i = j + 1
                while i < n and js[i].isalpha():
                    i += 1
                out.append("/x/")
                prev = "/"
                continue
        out.append(c)
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


def _js_sources(html):
    """All JS in the file: <script> blocks + inline on* handlers (the
    evolution-lab inspectorClose failure lived in an onclick)."""
    parts = re.findall(r"<script[^>]*>(.*?)</script>", html or "",
                       re.S | re.I)
    parts += re.findall(r"""\bon\w+\s*=\s*"([^"]*)\"""", html or "", re.I)
    parts += re.findall(r"""\bon\w+\s*=\s*'([^']*)'""", html or "", re.I)
    return _strip_js_noise("\n".join(parts))


def undefined_function_calls(html):
    """Bare calls foo(...) where foo is never defined in the file.
    Method calls (obj.foo()), builtins, keywords, declared variables,
    parameters and class/object method definitions all pass. Static,
    runs before any screenshot: builder inventing function names was
    evolution-lab run 52485139532 (inspectorClose, randomDNA)."""
    js = _js_sources(html)
    if not js.strip():
        return []
    defined = set(JS_BUILTINS)
    ident = r"[A-Za-z_$][\w$]*"
    # function/async/generator declarations + class declarations
    defined |= set(re.findall(
        r"\b(?:async\s+)?function\s*\*?\s*(" + ident + r")", js))
    defined |= set(re.findall(r"\bclass\s+(" + ident + r")", js))
    # const/let/var names (incl. function/arrow/class values, for-of vars)
    for decl in re.findall(r"\b(?:const|let|var)\s+([^;()]+)", js):
        head = decl.split("=")[0]
        defined |= set(re.findall(ident, head))
        for part in decl.split(","):
            m = re.match(r"\s*(" + ident + r")\s*=", part)
            if m:
                defined.add(m.group(1))
    # assignments: name = function/arrow/class, window.name = ...
    defined |= set(re.findall(
        r"(?<![\w$.])(" + ident + r")\s*=\s*(?:async\s+)?"
        r"(?:function\b|class\b|\([^)]*\)\s*=>|" + ident + r"\s*=>)", js))
    defined |= set(re.findall(
        r"\b(?:window|globalThis)\.(" + ident + r")\s*=", js))
    # parameters: function f(a, b), arrows, catch (e), method params
    for params in re.findall(r"\bfunction\s*\*?\s*(?:" + ident +
                             r")?\s*\(([^)]*)\)", js):
        defined |= set(re.findall(ident, params))
    for params in re.findall(r"\(([^()]*)\)\s*=>", js):
        defined |= set(re.findall(ident, params))
    defined |= set(re.findall(r"(?<![\w$.])(" + ident + r")\s*=>", js))
    defined |= set(re.findall(r"\bcatch\s*\(\s*(" + ident + r")", js))
    # import bindings, if any
    for imp in re.findall(r"\bimport\s+([^;]+?)\s+from\b", js):
        defined |= set(re.findall(ident, imp)) - {"as", "from"}
    # class/object method definitions:  name(args) {  at line start or
    # after { , ; — a bare call is never followed by a block like that.
    defined |= set(re.findall(
        r"(?:^|[{,;])\s*(?:async\s+|static\s+|get\s+|set\s+|\*\s*)?"
        r"(" + ident + r")\s*\([^()]*\)\s*\{", js, re.M))
    defined -= JS_KEYWORDS
    called = set()
    for m in re.finditer(r"(?<![\w$.])(" + ident + r")\s*(?:\?\.)?\s*\(",
                         js):
        name = m.group(1)
        if name in JS_KEYWORDS:
            continue
        # declaration site: function name( / class method handled above
        if re.search(r"\bfunction\s*\*?\s*$", js[max(0, m.start() - 20):
                                                 m.start()]):
            continue
        called.add(name)
    # new Foo without parentheses
    called |= {n for n in re.findall(r"\bnew\s+(" + ident + r")\b", js)
               if n not in JS_KEYWORDS}
    return sorted(called - defined)


FUNCTION_RULE = (
    "FUNCTION RULE: define every function you call. Never call a "
    "function name you invented without writing its definition in the "
    "same file (including names used in inline onclick handlers). "
    "Before finishing, list every bare call foo(...) in your JS and "
    "check each one has a matching function/const definition, or is a "
    "browser builtin. Method calls obj.foo() are fine. An undefined "
    "function call fails QA immediately, before any screenshot.\n")


ID_RULE = (
    "LOCKED ELEMENT IDS: the designer mockup defines the canonical id list "
    "below. In JavaScript use ONLY ids from this list. A new element is "
    "allowed ONLY if you add the element with that id to the HTML in the "
    "same output, so the HTML element and the JS reference appear together. "
    "NEVER reference an id in JS that does not exist as an element in your "
    "own HTML. Before finishing, check every getElementById/querySelector "
    "call against your HTML ids one by one.\n")


def qa_gate(html, spec, locked_ids=None):
    """Mechanical + identity + content QA. locked_ids = canonical id list
    extracted from the designer mockup; JS may reference a new id only when
    the element itself was added to the HTML in the same output."""
    problems = []
    low = (html or "").lower()
    if len(html) < 800:
        problems.append(f"file too small ({len(html)} bytes)")
    if "<title>" not in low:
        problems.append("missing <title>")
    if 'name="viewport"' not in low:
        problems.append("missing viewport meta (mobile)")
    if not is_complete_html(html):
        problems.append("incomplete HTML (truncated, no </html>)")
    for marker in ("lorem ipsum", "TODO", "placeholder text",
                   "[object object]"):
        if marker.lower() in low:
            problems.append(f"placeholder/broken marker: {marker}")
    # "undefined" is legitimate JS (typeof x !== 'undefined', x === undefined).
    # Flag only when it would be rendered as visible text to the user.
    visible_undefined = (
        r">\s*undefined\s*<"                                   # >undefined<
        r"|<title>[^<]*\bundefined\b"                          # title text
        r"|<h[1-6][^>]*>[^<]*\bundefined\b"                    # heading text
        r"|\b(?:textContent|innerText|innerHTML)\s*=\s*['\"`][^'\"`]*\bundefined\b"
        r"|\bdocument\.title\s*=\s*['\"`][^'\"`]*\bundefined\b"
        r"|\b(?:placeholder|value|alt|title)\s*=\s*['\"][^'\"]*\bundefined\b")
    if re.search(visible_undefined, html, re.I):
        problems.append("placeholder/broken marker: visible 'undefined' text")
    if "<script" not in low and "<button" not in low:
        problems.append("no interactive element found")
    if low.count("<script") != low.count("</script>"):
        problems.append("unbalanced <script> tags")
    # Runtime crash class: JS referencing element ids that do not exist
    # (evolution-lab 2026-12-28: resetBtn vs btnReset, QA passed, app dead).
    ids = set(extract_ids(html))
    # Dynamically created elements count: el.id='x', setAttribute, or
    # id="x" inside a JS template string injected into the DOM.
    ids |= set(re.findall(r"\.id\s*=\s*['\"]([^'\"]+)['\"]", html))
    ids |= set(re.findall(
        r"setAttribute\(\s*['\"]id['\"]\s*,\s*['\"]([^'\"]+)['\"]", html))
    refs = js_id_refs(html)
    missing = sorted(refs - ids)
    if missing:
        problems.append(
            "JS references missing element ids (not in HTML"
            + (f", locked mockup ids are {sorted(locked_ids)}" if locked_ids else "")
            + f"): {missing}. Fix: use a locked id, or add the element "
            "with that id to the HTML in the same output.")
    dupes = sorted({i for i in re.findall(r'id=["\']([^"\']+)["\']', html)
                    if re.findall(r'id=["\']' + re.escape(i) + r'["\']', html).__len__() > 1})
    if dupes:
        problems.append(f"duplicate element ids in HTML: {dupes}")
    # Same invention class one layer up: calls to functions never defined
    # (evolution-lab run 52485139532: inspectorClose, then randomDNA after
    # repair). Static gate, exact names, before any screenshot.
    undef = undefined_function_calls(html)
    if undef:
        problems.append(
            "JS calls undefined functions (not defined anywhere in the "
            f"file): {undef}. Fix: define every function you call in the "
            "same output, or remove the call. Do not invent function names.")
    syntax = js_syntax_problem(html)
    if syntax:
        problems.append(syntax + ". Fix the syntax; output complete JS.")
    # Identity: requested name or core feature must be present.
    name = str(spec.get("name", "")).strip()
    core = str(spec.get("core_feature", "")).strip()
    def present(phrase):
        words = [w for w in re.findall(r"[A-Za-z0-9\u0590-\u05FF]{3,}", phrase)]
        return words and sum(w.lower() in low for w in words) >= max(1, len(words) // 2)
    if name and not present(name) and not present(core):
        problems.append(f"identity: app does not mention '{name}' / core "
                        f"feature '{core}' (wrong product?)")
    if spec.get("language") == "he" and 'dir="rtl"' not in low:
        problems.append("Hebrew app missing dir=rtl")
    return problems



VISUAL_MIN_SCORE = 6


CANVAS_CHECK_JS = """() => {
  const out = [];
  for (const c of document.querySelectorAll('canvas')) {
    if (c.width < 50 || c.height < 50) continue;
    try {
      const ctx = c.getContext('2d');
      const d = ctx.getImageData(0, 0, c.width, c.height).data;
      const colors = new Set(); let painted = 0, total = 0;
      for (let i = 0; i < d.length; i += 4 * 97) {
        total++;
        if (d[i + 3] > 0) { painted++; colors.add(d[i] + ',' + d[i+1] + ',' + d[i+2]); }
      }
      out.push({id: c.id || '(no id)', paintedRatio: total ? painted / total : 0,
                colors: colors.size});
    } catch (e) { out.push({id: c.id || '(no id)', error: String(e)}); }
  }
  return out;
}"""

SKIP_CLICK = ("מחק", "delete", "remove", "קנה", "buy", "pay", "שלם",
              "התנתק", "logout", "sign out")


def screenshot_html(html, out_dir, interact=False):
    """Render generated HTML headless at iPhone + desktop, screenshot both.
    With interact=True (built app, not mockup): after the screenshot,
    click visible buttons + canvas like a user, collect runtime errors,
    and pixel-check canvases are not blank. Returns
    (paths, console_errors, interaction_problems)."""
    from playwright.sync_api import sync_playwright
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    errors, paths, problems = [], [], []
    exe = os.environ.get("CHROMIUM_PATH") or None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=exe)
        for name, vp in (("iphone", {"width": 390, "height": 844}),
                         ("desktop", {"width": 1280, "height": 800})):
            page = browser.new_page(viewport=vp)
            page.on("console", lambda m: errors.append(m.text[:200])
                    if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            # Serve on a fake http origin: set_content is an opaque
            # origin where localStorage throws (false QA failure).
            def _route(route):
                if route.request.url.startswith("http://manager.test/"):
                    route.fulfill(status=200, content_type="text/html",
                                  body=html)
                else:
                    route.continue_()
            page.route("**/*", _route)
            page.goto("http://manager.test/app", wait_until="load",
                      timeout=30000)
            page.wait_for_timeout(1800)  # let animation/canvas draw
            shot = out_dir / f"{name}.png"
            page.screenshot(path=str(shot))
            paths.append(shot)
            if interact and name == "iphone":
                before = len(errors)
                try:
                    buttons = page.query_selector_all(
                        "button, [role=button], input[type=button], "
                        "input[type=submit]")
                    clicked = 0
                    for b in buttons[:14]:
                        label = ""
                        try:
                            try:
                                label = (b.inner_text(timeout=500) or "").strip()
                            except Exception:
                                label = ""
                            if any(s in label.lower() for s in SKIP_CLICK):
                                continue
                            if not b.is_visible():
                                continue
                            b.scroll_into_view_if_needed(timeout=2000)
                            b.click(timeout=3000)
                            clicked += 1
                            page.wait_for_timeout(350)
                        except Exception as e:
                            print("click failed:", label[:30],
                                  str(e)[:220].replace("\n", " "))
                            continue
                    for c in page.query_selector_all("canvas")[:2]:
                        try:
                            if c.is_visible():
                                c.click(timeout=2000)
                                page.wait_for_timeout(350)
                        except Exception:
                            continue
                    print(f"interaction test: clicked {clicked} buttons")
                    if buttons and clicked == 0:
                        problems.append(
                            "controls exist but none could be clicked "
                            "(canvas/overlay likely covers them); fix "
                            "z-index/pointer-events so panels sit above "
                            "the canvas")
                    in_view = page.evaluate("""() => {
                      const els = document.querySelectorAll(
                        'button, input, select, [role=button]');
                      return [...els].some(e => {
                        const r = e.getBoundingClientRect();
                        return r.width > 0 && r.top >= 0 &&
                               r.top < innerHeight && r.bottom > 0;
                      });
                    }""")
                    if buttons and not in_view:
                        problems.append(
                            "no control visible in the mobile first "
                            "viewport; controls are below the fold "
                            "(mobile-first layout broken)")
                    page.wait_for_timeout(900)
                    page.screenshot(path=str(out_dir / "iphone-after-clicks.png"))
                    canvases = page.evaluate(CANVAS_CHECK_JS)
                    print("canvas pixel check:", canvases)
                    for cv in canvases:
                        if "error" not in cv and cv["colors"] <= 5:
                            problems.append(
                                f"canvas #{cv['id']} is blank/near-empty "
                                f"({cv['colors']} colors after load + clicks); "
                                "the main visual area must show rich "
                                "visible content, not a few dots")
                except Exception as e:
                    print("interaction test failed (noted, not fatal):", e)
                new_errors = errors[before:]
                if new_errors:
                    problems.append(
                        "runtime JS errors after clicking controls: "
                        + str(new_errors[:3]))
            page.close()
        browser.close()
    return paths, errors, problems


def visual_judge(spec, design, shot_paths, console_errors, mockup_path=None):
    """Vision judge + critic in ONE request: compares result screenshots
    against the designer mockup screenshot, judges polish and spec match.
    Raises on vision failure; caller marks SKIPPED, never passed."""
    def data_uri(path):
        # Downscale to <=720px JPEG: smaller payload = faster vision call,
        # fewer safety-screening timeouts; layout judgment survives.
        try:
            import io
            from PIL import Image
            img = Image.open(path).convert("RGB")
            if img.width > 720:
                img = img.resize((720, int(img.height * 720 / img.width)))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=72)
            return ("data:image/jpeg;base64," +
                    base64.b64encode(buf.getvalue()).decode())
        except Exception as e:
            print("judge image downscale failed, sending PNG:", e)
            return ("data:image/png;base64," +
                    base64.b64encode(Path(path).read_bytes()).decode())
    images = [data_uri(p) for p in shot_paths]
    mockup_note = ""
    if mockup_path and Path(mockup_path).exists():
        images.append(data_uri(mockup_path))
        mockup_note = ("The LAST image is the designer mockup (target look). "
                       "Compare the result against it: layout, colors, "
                       "hierarchy. Big divergence = defect.\n")
    prompt = (
        "Screenshots of a generated web app: first iPhone 390x844, "
        "second desktop 1280x800. Judge ONLY what you see.\n" + mockup_note +
        f"Spec: {json.dumps(spec, ensure_ascii=False)[:1500]}\n"
        f"Design intent: {json.dumps(design, ensure_ascii=False)[:800]}\n"
        f"Browser console errors: {console_errors[:5]}\n"
        "Check: layout broken, overlapping elements, clipped/cut text, "
        "unreadable text, empty/blank canvas or main area, controls too "
        "small or unusable, matches spec, overall polish.\n"
        'Output ONLY JSON: {"score": 0-10, "defects": ["concrete defect '
        'the builder can fix, most important first", ...], '
        '"critique": "biggest weakness in one sentence"}. '
        "Score 10 = polished product, 6 = usable but rough, "
        "below 6 = broken/ugly, must repair. "
        "Empty defects list only if it truly looks good.")
    text = call_model("You are the visual QA tester and critic. You look "
                      "at real screenshots and judge the rendered result, "
                      "not code. You advise and gate on looks/spec match.",
                      prompt, 700, images=images, max_http_retries=2)
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise RuntimeError("visual judge returned no JSON: " + (text or "")[:200])
    verdict = json.loads(m.group(0))
    score = float(verdict.get("score", 0))
    defects = [str(d)[:200] for d in verdict.get("defects") or []]
    verdict = {"score": score, "defects": defects,
               "critique": str(verdict.get("critique", ""))[:300],
               "console_errors": console_errors[:5],
               "screenshots": [str(p) for p in shot_paths]}
    problems = []
    if score < VISUAL_MIN_SCORE:
        problems.append(f"visual QA score {score}/10 below {VISUAL_MIN_SCORE}: "
                        + ("; ".join(defects) or "looks broken/unpolished"))
    elif defects and any(w in " ".join(defects).lower() for w in
                         ("overlap", "clipped", "cut off", "blank", "empty",
                          "unreadable", "broken")):
        problems.append(f"visual QA critical defects (score {score}/10): "
                        + "; ".join(defects))
    return problems, verdict

def fetch_existing_index(repo):
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/Ohad-apps/{repo}",
            headers={"Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            branch = json.loads(r.read()).get("default_branch", "main")
        req = urllib.request.Request(
            f"https://raw.githubusercontent.com/Ohad-apps/{repo}/{branch}/index.html")
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace"), branch
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, "no existing index.html (new app in this repo)"
        return None, f"existing-app check HTTP {e.code} (continuing, noted)"
    except Exception as e:
        return None, f"existing-app check failed: {e} (continuing, noted)"


def lessons():
    p = ROOT / "registry" / "lessons.md"
    return p.read_text()[:3000] if p.exists() else ""


def main():
    dest = resolve_effective(parse_destination(BODY, TITLE))
    slug = dest["repo"]
    task = re.sub(r"^\[manager\]\s*", "", TITLE)[:80]
    states, results = {}, {}
    def mark(agent, state, note):
        states[agent] = (state, note)
        if state in ("done", "failed"):
            results[agent] = {"ok": state == "done", "note": note}
        set_status(task, states)
    try:
        # Life-probe before spending real quota (visible, counted).
        mark("researcher", "working", "בדיקת חיים למודל")
        call_model("Reply with OK only.", "ping", 64)
        print(f"life-probe OK: {MODEL}")

        existing_html, existing_note = (None, "")
        if dest["mode"] == "existing":
            existing_html, existing_note = fetch_existing_index(dest["repo"])
            print("destination:", describe(dest), "|", existing_note)

        mark("researcher", "working", "קורא קבצים מצורפים")
        attach_summary, attach_warnings = "", []
        images, pdf_texts, attach_warnings = att.collect(BODY)
        if images or pdf_texts:
            try:
                attach_summary = call_model(
                    "You are the vision intake of a software factory. You read "
                    "the boss's attachments so the builder does not have to guess.",
                    att.summary_prompt(TITLE, pdf_texts, len(images)),
                    1200, images=images or None)
            except Exception as e:
                attach_warnings.append(f"vision summary failed: {e}")
        if attach_warnings:
            for w in attach_warnings:
                record_error(f"manager-app/{slug}", "attachment", w[:200],
                             "download/parse/vision failure",
                             "continued with prompt only, warned on issue",
                             "attachment failures recorded + warned, never silent")
            comment("אזהרה: חלק מהקבצים המצורפים לא נקראו, ממשיכים עם "
                    "הבקשה עצמה. לא שקט:\n- " + "\n- ".join(attach_warnings))

        # Researcher (spec) and designer (static mockup) in PARALLEL:
        # designer works from the request itself, no need to wait for spec.
        mark("researcher", "working", "מפרט (במקביל למעצב)")
        mark("designer", "working", "מוקאפ (במקביל לחוקר)")
        def do_research():
            return json_stage(
                "You are the researcher. Output ONLY a JSON object: "
                '{"name": str, "goal": str, "core_feature": str, '
                '"screens": [str], "features": [str], "data": str, '
                '"acceptance_tests": [str], '
                '"language": "he"|"en"}. acceptance_tests: 4-7 concrete '
                'observable checks a tester can verify in the rendered '
                'page (e.g. "clicking pause stops movement", "population '
                'number changes over time"). No code, no prose.',
                f"Request title: {TITLE}\nDestination: {describe(dest)}\n"
                f"Existing app: {existing_note}\n\n{BODY[:6000]}"
                + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else "")
                + (f"\n\nAttachment summary:\n{attach_summary[:4000]}"
                   if attach_summary else ""),
                ["name", "goal", "core_feature", "features"], "spec")
        def do_design():
            return call_model(
                "You are the designer. Output ONLY a complete static "
                "HTML/CSS page skeleton: layout, colors, typography, "
                "realistic sample content, mobile-first, Hebrew RTL if "
                "the request is Hebrew, <title> and viewport meta. "
                "NO JavaScript at all. Restrained colors, no "
                "gradients/glow, no generic AI-slop cards. This skeleton "
                "IS the final page structure: the builder will only add "
                "JavaScript into it, never rewrite your HTML/CSS. Make "
                "it look like a finished polished product with sample "
                "values everywhere. Canvas elements get explicit CSS "
                "width/height. Canvas must never overlay controls: "
                "panels/buttons get position relative + z-index above "
                "canvas. "
                "CRITICAL: give EVERY element the app will need a unique "
                "descriptive camelCase id attribute: canvas, every button, "
                "slider, select, stat value, chart, panel, modal, list. "
                "These ids become the locked canonical list the builder's "
                "JavaScript must use; an element without an id cannot be "
                "wired up later.",
                f"Request title: {TITLE}\n\n{BODY[:4000]}"
                + (f"\n\nEXTRA EMPHASIS (boss instruction): {EXTRA}" if EXTRA else ""),
                6000)
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_spec, f_mock = ex.submit(do_research), ex.submit(do_design)
            spec = f_spec.result()
            mockup_html = extract_html(f_mock.result())
        if mockup_html:
            mockup_html = fix_skeleton(mockup_html, spec)
        locked_ids = extract_ids(mockup_html)
        print(f"locked mockup ids ({len(locked_ids)}): {locked_ids}")
        mark("researcher", "done", "מפרט מוכן")
        design = {"mockup": "static HTML/CSS mockup screenshot is the target"}
        mockup_shot = None
        if mockup_html:  # partial mockup still renders; screenshot is the target
            try:
                shots, _, _ = screenshot_html(
                    mockup_html, ROOT / "build-output" / "screenshots")
                mockup_shot = shots[0].rename(
                    shots[0].with_name("mockup-iphone.png"))
                shots[1].rename(shots[1].with_name("mockup-desktop.png"))
                mark("designer", "done", "מוקאפ מוכן ומצולם")
            except Exception as e:
                print("mockup screenshot failed (builder gets HTML only):", e)
                mark("designer", "done", "מוקאפ מוכן (צילום נכשל)")
        else:
            mockup_html = ""
            mark("designer", "failed", "מוקאפ לא תקין, הבונה בלי מוקאפ")

        # Skeleton-first: designer mockup is the locked HTML/CSS, builder
        # writes ONLY JavaScript. Whole-file rewrites invented ids, then
        # functions, repair after repair (evolution-lab 2026-12-29).
        skeleton_mode = bool(mockup_html) and len(locked_ids) >= 4
        print("skeleton mode:", skeleton_mode, "locked ids:", len(locked_ids))
        mark("lead", "working", "בונה JS לתוך שלד המעצב" if skeleton_mode else "בונה")
        html, problems = "", ["not built yet"]
        prev_js, prev_css = "", ""
        defect_history = []  # RubSE: selected targets, avoid repeats
        visual_verdict, visual_skipped, visual_repairs = {}, False, 0
        for attempt in range(3):  # initial + max 2 bounded repairs
            if skeleton_mode:
                prompt = (
                    "You write ONLY the JavaScript for a finished page "
                    "skeleton. The HTML/CSS already exists and is locked; "
                    "the pipeline injects your JS before </body>.\n\n"
                    f"Canonical spec JSON:\n{json.dumps(spec, ensure_ascii=False)}\n\n"
                    f"Page skeleton HTML (locked, do NOT rewrite it):\n{mockup_html[:7000]}\n\n"
                    + ID_RULE + f"Locked ids: {locked_ids}\n\n"
                    + FUNCTION_RULE + "\n"
                    + (f"Attachments:\n{attach_summary[:3000]}\n\n" if attach_summary else "")
                    + f"Lessons:\n{lessons()}\n\n"
                    "Acceptance tests your JS must pass in the rendered "
                    f"page: {spec.get('acceptance_tests', [])}\n"
                    "Implement in this order, one section per step with a "
                    "short comment header: 1) state+config 2) element "
                    "refs 3) core simulation/logic 4) rendering 5) "
                    "controls wiring 6) stats/panels update 7) init+loop. "
                    "Rules: real functionality, wire EVERY control in the "
                    "skeleton, update every stat/panel id with live values, "
                    "animation via requestAnimationFrame, canvas sized to "
                    "its element (set canvas.width/height from clientWidth/"
                    "clientHeight), handle resize. New UI elements only via "
                    "document.createElement appended to an existing locked "
                    "container. External data: keyless APIs only, never "
                    "invent data/endpoints; on failure show sample/offline "
                    "data and finish. Wrap init in DOMContentLoaded or run "
                    "immediately (script is last in body). "
                    "Output: optionally one ```css block with small visual "
                    "overrides, then ONE ```js block with the complete "
                    "JavaScript. No HTML, no explanation."
                    + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else ""))
                if problems and attempt == 1:
                    # Evidence: concrete execution feedback + explicit
                    # must-change instruction + diagnosis before fix
                    # (self-debugging studies, RESEARCH.md).
                    prompt += ("\n\n" + ID_RULE + FUNCTION_RULE
                               + f"Locked ids: {locked_ids}\n"
                               "REPAIR ROUND: one prioritized focused fix. "
                               "Fix the FIRST/most important problem below, "
                               "keep everything else working, do not "
                               "redesign. Your returned code MUST differ "
                               "from the previous JS; returning unchanged "
                               "code is a failure. Start the JS with one "
                               "// DIAGNOSIS: comment naming the root "
                               "cause, then the fix. Return the COMPLETE "
                               "corrected JS (css block only if needed). "
                               f"Problems in priority order: {problems}\n"
                               f"Already-targeted defects, do not repeat "
                               f"or regress: {defect_history}\n"
                               f"Previous JS:\n{prev_js[:9000]}")
                elif problems and attempt == 2:
                    # Evidence: anchoring - conditioning on failed code
                    # reproduces it; fresh resample with only the failure
                    # summary (blind-resampling / self-repair studies).
                    prompt += ("\n\n" + ID_RULE + FUNCTION_RULE
                               + f"Locked ids: {locked_ids}\n"
                               "FRESH ATTEMPT: previous JS failed twice and "
                               "is deliberately NOT shown. Write the JS "
                               "from scratch, simpler than you think: fewer "
                               "features done correctly beats many broken. "
                               "Avoid these exact failures: "
                               f"{defect_history + problems}")
            else:
                prompt = (
                    "Build a complete single-file web app.\n\n"
                    f"Canonical spec JSON:\n{json.dumps(spec, ensure_ascii=False)}\n\n"
                    + (f"Mockup HTML:\n{mockup_html[:6000]}\n\n" if mockup_html else "\n")
                    + (ID_RULE + f"Locked ids: {locked_ids}\n\n" if locked_ids else
                       "Define every element id in the HTML first, then reference "
                       "only ids that exist in your HTML.\n\n")
                    + FUNCTION_RULE + "\n"
                    + (f"Attachments:\n{attach_summary[:3000]}\n\n" if attach_summary else "")
                    + f"Lessons:\n{lessons()}\n\n"
                    "Rules: one self-contained HTML file, inline CSS/JS, mobile-first, "
                    "real functionality not a mockup, Hebrew RTL if language=he. "
                    "External data: keyless APIs only, never invent data or API "
                    "endpoints; if an external call fails show sample/offline data "
                    "and finish. Output ONLY the HTML in a code block."
                    + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else ""))
                if existing_html:
                    prompt += ("\n\nUPDATE/REPAIR pinned to the existing app in this "
                               "repo: same identity, smallest diff that satisfies "
                               "the request, never replace it with an unrelated "
                               f"app. Current index.html:\n{existing_html[:9000]}")
                if problems and attempt:
                    prompt += ("\n\n" + ID_RULE + FUNCTION_RULE
                               + f"Locked ids: {locked_ids}\n"
                               "REPAIR ROUND: one prioritized focused fix. "
                               f"Problems in priority order: {problems}\n"
                               f"Previous HTML:\n{html[:9000]}")
            # No mockup image to builder in skeleton mode: skeleton HTML is
            # already in prompt, image only triggered NVIDIA 503s.
            mockup_img = None
            if not skeleton_mode and mockup_shot and Path(mockup_shot).exists():
                mockup_img = ["data:image/png;base64," + base64.b64encode(
                    Path(mockup_shot).read_bytes()).decode()]
            def build_once(images):
                text = call_model(
                    "You are the lead builder. You write the whole core yourself.",
                    prompt, 7000, images=images, max_http_retries=2)
                if skeleton_mode:
                    js, css = extract_js_css(text)
                    js = continue_js(js)
                    return assemble_skeleton(mockup_html, js, css), js, css
                return continue_html(extract_html(text)), "", ""
            try:
                html, prev_js, prev_css = build_once(mockup_img)
            except RuntimeError as e:
                if not (mockup_img and "503" in str(e)):
                    raise
                print("builder image 503; retrying text-only:", e)
                mark("lead", "working", "503 על תמונת מוקאפ, בונה בלי תמונה")
                html, prev_js, prev_css = build_once(None)
            mark("tester", "working", f"בדיקה {attempt + 1} מכנית, אז ויזואלית")
            # Mechanical/static QA FIRST (ids, undefined functions, ...).
            # Screenshot only when it passes: no point rendering, judging
            # or spending vision quota on code that statically cannot run.
            # Candidate always saved as artifact for diagnosis, even
            # when QA fails (publish only uses it on BUILD OK).
            cand = ROOT / "build-output" / "screenshots"
            cand.mkdir(parents=True, exist_ok=True)
            (cand / "candidate.html").write_text(html)
            problems = qa_gate(html, spec, locked_ids)
            shot_paths, console_errors = [], []
            if not problems:
                try:
                    shot_paths, console_errors, interact_problems = \
                        screenshot_html(
                            html, ROOT / "build-output" / "screenshots",
                            interact=True)
                    problems = problems + interact_problems
                except Exception as e:
                    shot_paths, console_errors = [], [f"screenshot failed: {e}"]
                    print("screenshot capture failed:", e)
            # Runtime crash in the rendered page = QA failure, judge or not.
            js_errors = [e for e in console_errors
                         if "favicon" not in e.lower()]
            if js_errors:
                problems = problems + [f"runtime JS errors in rendered page: {js_errors[:3]}"]
            if not problems and shot_paths:
                mark("tester", "working", "בדיקה ויזואלית: שופט צילומי מסך")
                mark("critic", "working", "מבקר בתוך השופט הוויזואלי")
                try:
                    problems, visual_verdict = visual_judge(
                        spec, design, shot_paths, console_errors, mockup_shot)
                    visual_skipped = False
                    print("VISUAL QA:", json.dumps(visual_verdict,
                                                   ensure_ascii=False)[:500])
                    if problems:
                        visual_repairs += 1
                except Exception as e:
                    # Vision 503 after one retry: SKIPPED, visible, never
                    # claimed passed. Mechanical result stands.
                    visual_skipped = True
                    visual_verdict = {"skipped": str(e)[:200]}
                    problems = []
                    mark("tester", "working",
                         "ויזואלי דולג (מודל ראייה לא זמין), לא עבר")
                    record_error(f"manager-app/{slug}", "visual-qa",
                                 f"visual QA skipped: {e}"[:200],
                                 "vision model 503/unavailable after retry",
                                 "reported skipped in status/meta, not passed",
                                 "visual-skipped flag; screenshots in artifacts")
            elif not problems and not shot_paths:
                visual_skipped = True
                visual_verdict = {"skipped": "screenshot capture failed"}
            if not problems:
                break
            defect_history.append(problems[0][:160])
            mark("tester", "failed", "; ".join(problems)[:80])
            mark("lead", "working", f"תיקון {attempt + 1}")
        if problems:
            record_error(f"manager-app/{slug}", "qa",
                         "QA gate: " + "; ".join(problems)[:180],
                         "builder output failed mechanical/identity QA",
                         "bounded repairs exhausted, visible stop",
                         "identity + mechanical QA gate before publish")
            raise RuntimeError("QA gate failed after repairs: " + "; ".join(problems))
        mark("lead", "done", "בנוי")
        mark("tester", "done",
             "מכני עבר, ויזואלי דולג (לא עבר)" if visual_skipped else
             f"מכני + ויזואלי עברו (ציון {visual_verdict.get('score', '?')}/10)")

        # Critic merged into the visual judge (one request, not two).
        critic_skipped = visual_skipped
        if visual_skipped:
            critique = ("SKIPPED (visual judge/critic unavailable). "
                        "Not a pass.")
            mark("critic", "failed", "דולג עם השופט הוויזואלי")
        else:
            critique = (f"Visual score {visual_verdict.get('score')}/10. "
                        + visual_verdict.get("critique", "")
                        + " Defects: " + "; ".join(visual_verdict.get("defects", [])))
            mark("critic", "done", "ביקורת מהשופט הוויזואלי")

        out = ROOT / "build-output"
        out.mkdir(exist_ok=True)
        # Whitelist: builder output is app files only, never platform files.
        (out / "index.html").write_text(html)
        (out / "meta.json").write_text(json.dumps(
            {"slug": slug, "task": task, "destination": dest,
             "existing_app": bool(existing_html), "critic_skipped": critic_skipped,
             "visual_qa": visual_verdict, "visual_skipped": visual_skipped,
             "visual_repairs": visual_repairs, "locked_ids": locked_ids,
             "skeleton_mode": skeleton_mode,
             "agent_results": results, "requests": REQUESTS["count"],
             "spec": json.dumps(spec, ensure_ascii=False, indent=1),
             "design": json.dumps(design, ensure_ascii=False, indent=1),
             "critique": critique}, ensure_ascii=False))
        set_status(task, states)
        commit(["status.json", "registry/errors.json"],
               f"build done {slug} from issue #{ISSUE}, awaiting publish")
        print("BUILD OK", slug, "requests:", REQUESTS["count"])
        return 0
    except Exception as e:
        for a in AGENTS:
            if states.get(a, ("idle", ""))[0] == "working":
                states[a] = ("failed", str(e)[:80])
                results[a] = {"ok": False, "note": str(e)[:80]}
        try:
            set_status(task, states)
            record_error(f"manager-app/{slug}", "pipeline", str(e)[:200],
                         "see issue log", "visible stop, no silent fallback",
                         "status + registry + issue comment on every failure")
            commit(["status.json", "registry/errors.json"], f"record failure {slug}")
        except Exception as inner:
            print("failure recording also failed:", inner)
        comment(f"הבנייה נכשלה ועצרה בצורה גלויה.\n\nשגיאה: `{e}`\n"
                "השגיאה נרשמה במרשם. אין fallback שקט למודל אחר.")
        print("FAILED:", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
