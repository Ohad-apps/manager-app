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
import orchestrator as orch
import apk as apkmod
import opencode_builder as ocb

ROOT = Path(__file__).resolve().parent.parent
# Owner 2026-12-30: ALL text agents (planner/researcher/designer/builder)
# run Nemotron 3 Ultra with HIGH thinking; on model failure they switch
# VISIBLY to Nemotron 3.5 Super (log + registry + status/meta), sticky
# for the rest of the run. Exact IDs probed live 2026-12-30: Ultra
# answered with thinking + reasoning_budget. Vision (judge + attachment
# intake) stays on 3.5 Super VL - Ultra is text-only here.
PRIMARY_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
FALLBACK_MODEL = os.environ.get(
    "FALLBACK_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
MODEL = os.environ.get("MODEL", PRIMARY_MODEL)
VISION_MODEL = FALLBACK_MODEL
HIGH_REASONING_BUDGET = 8192
MODEL_FALLBACK = {"active": False, "events": []}
# Vision judge models (owner 2026-12-29: judge can be Nemotron 3.5 Super).
# Exact IDs probed against NVIDIA /models: the only 3.5 Super is the VL
# below; fallback is Nano Omni (multimodal). Fallback is VISIBLE in log,
# verdict and meta - never silent. All fail = skipped = publish held.
JUDGE_MODELS = [m.strip() for m in os.environ.get(
    "JUDGE_MODELS",
    "nvidia/nemotron-3.5-super-vl-120b-a12b,"
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning").split(",") if m.strip()]
API_KEY = os.environ.get("NVIDIA_API_KEY", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "Ohad-apps/manager-app")
ISSUE = os.environ.get("ISSUE_NUMBER", "")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")
EXTRA = os.environ.get("EXTRA_INSTRUCTION", "").strip()
AGENTS = ["researcher", "designer", "lead", "tester", "critic"]
REQUESTS = {"count": 0, "last": 0.0, "stamps": [], "peak_rpm": 0}
# Shared 40 RPM token bucket (orchestrator.py): burst 2 admits the
# researcher+designer parallel pair, refill 38/min, so no 60s window
# exceeds 40 admissions. Tokens unlimited; rate is the constraint.
BUCKET = orch.TokenBucket(capacity=2, refill_per_minute=38)
PLAN = {"plan": None}
_PACE_LOCK = threading.Lock()
SILENCE_WATCHDOG_S = 120


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit(paths, message):
    """Bot commit with loop guard + fetch/rebase retry (concurrent
    pushes). If rebase conflicts (a platform push landed mid-build,
    city run 52521467074), do NOT just print and leave status stale:
    abort, reset to origin/main, re-apply this run's files (registry
    entries merged, status/plans overwritten as newest), retry."""
    for attempt in range(4):
        git("add", *paths)
        if git("diff", "--cached", "--quiet").returncode != 0:
            git("-c", "user.name=github-actions[bot]",
                "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                "commit", "-m", message + " [skip ci]")
        if git("push").returncode == 0:
            return
        saved = {}
        for path in paths:
            f = ROOT / path
            if f.exists():
                saved[path] = f.read_text()
        git("fetch", "origin", "main")
        if git("rebase", "origin/main").returncode == 0:
            continue
        print("commit rebase conflict; merging onto origin/main")
        git("rebase", "--abort")
        git("reset", "--hard", "origin/main")
        for path, content in saved.items():
            f = ROOT / path
            f.parent.mkdir(parents=True, exist_ok=True)
            if path.endswith("registry/errors.json") and f.exists():
                merged = orch.merge_errors(json.loads(content),
                                           json.loads(f.read_text()))
                f.write_text(json.dumps(merged, ensure_ascii=False,
                                        indent=1))
            else:
                f.write_text(content)
    print("push failed after rebase/merge retries (status may be stale)")


def set_status(task, states):
    data = {"updated": now(), "issue": int(ISSUE) if ISSUE.isdigit() else None,
            "task": task, "requests": REQUESTS["count"],
            "model": {"primary": MODEL, "fallback": FALLBACK_MODEL,
                      "fallback_active": MODEL_FALLBACK["active"],
                      "fallback_events": MODEL_FALLBACK["events"][-5:]},
            "plan": ({"project_type": PLAN["plan"]["project_type"],
                      "genre_skill": PLAN["plan"].get("genre_skill"),
                      "estimated_requests":
                          PLAN["plan"].get("estimated_requests")}
                     if PLAN["plan"] else None),
            "rate": {**BUCKET.snapshot(),
                     "observed_rpm": observed_rpm(),
                     "peak_rpm": REQUESTS["peak_rpm"]},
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


def observed_rpm():
    """Model requests admitted in the trailing 60 seconds."""
    cutoff = time.time() - 60
    with _PACE_LOCK:
        REQUESTS["stamps"] = [t for t in REQUESTS["stamps"] if t > cutoff]
        return len(REQUESTS["stamps"])


def _pace(label=""):
    """40 RPM token-bucket pacing shared by ALL model calls (parallel
    researcher+designer admitted under the limit; retries count too).
    Queues visibly in the log instead of bursting into a 429."""
    waited = BUCKET.acquire(label)
    with _PACE_LOCK:
        REQUESTS["last"] = time.time()
        REQUESTS["count"] += 1
        REQUESTS["stamps"].append(REQUESTS["last"])
    rpm = observed_rpm()
    with _PACE_LOCK:
        REQUESTS["peak_rpm"] = max(REQUESTS["peak_rpm"], rpm)
    print(f"rate: request #{REQUESTS['count']} ({label or '-'}) "
          f"admitted, observed {rpm}/min of {BUCKET.limit_rpm} limit"
          + (f", queued {waited:.1f}s in token bucket" if waited else ""),
          flush=True)


def _call_model_once(system, user, max_tokens=800, images=None, max_http_retries=6, thinking=True, label="", model=None):
    """Streaming call, HIGH thinking by default (owner 2026-12-30).
    Reasoning budget capped at half the output budget so thinking cannot
    eat a small call whole (run 52367831876). Thinking call that returns
    empty falls back ONCE to thinking-off on the SAME model, visibly
    recorded; model failure itself is handled by call_model wrapper."""
    if not API_KEY:
        raise RuntimeError("NVIDIA_API_KEY secret is missing")
    content = ([{"type": "text", "text": user}] +
               [{"type": "image_url", "image_url": {"url": u}} for u in images]
               if images else user)
    budget = max(int(max_tokens), 256)
    last_err = None
    empty_tries = 0
    for attempt in range(max_http_retries):
        kwargs = {"enable_thinking": bool(thinking)}
        if thinking:
            kwargs["reasoning_budget"] = min(
                HIGH_REASONING_BUDGET, max(1024, budget // 2))
        payload = {"model": model or MODEL, "temperature": 0.4, "max_tokens": budget,
                   "stream": True,
                   "chat_template_kwargs": kwargs,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": content}]}
        _pace(label)
        _t0 = time.time()
        req = urllib.request.Request(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Authorization": f"Bearer {API_KEY}",
                     "Content-Type": "application/json"})
        try:
            out, reasoning, finish = [], [], None
            # Silence watchdog ONLY, no total cap (owner rule): the
            # socket timeout applies per read, so every streamed chunk -
            # reasoning tokens included - resets it. A thinking call may
            # run many minutes while reasoning streams; only true
            # silence >120s with no bytes at all trips it. Reasoning is
            # printed to the log as it arrives, so thinking >1min is
            # visibly alive, never counted as no output.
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
                          or delta.get("reasoning")
                          or msg.get("reasoning_content")
                          or msg.get("reasoning") or "")
                    if rc:
                        reasoning.append(rc)
                        print(rc, end="", flush=True)  # stream to log
                    if c:
                        print(c, end="", flush=True)
                        out.append(c)
            print()
            text = "".join(out)
            print(f"model call {label or '-'} model={model or MODEL} thinking={bool(thinking)} "
                  f"reasoning_chars={len(''.join(reasoning))} "
                  f"content_chars={len(text)} "
                  f"elapsed={time.time() - _t0:.1f}s", flush=True)
            if text.strip():
                return text
            # Reasoning-only / empty: salvage only if reasoning itself
            # contains a complete usable artifact (JSON/HTML), else retry.
            rtext = "".join(reasoning)
            if ("<!doctype html" in rtext.lower() and "</html>" in rtext.lower()) or \
               (rtext.strip().startswith("{") and rtext.strip().endswith("}")):
                print("content empty; salvaged complete artifact from reasoning")
                return rtext
            if thinking:
                print(f"THINKING EMPTY ({label}): visible fallback to "
                      "thinking-off once", flush=True)
                record_error("manager-app", "thinking-empty",
                             f"{label} thinking call returned empty "
                             f"content (reasoning_chars={len(rtext)})",
                             "reasoning consumed budget",
                             "one thinking-off retry, recorded",
                             "thinking only researcher/designer, large budget")
                thinking = False
                continue
            empty_tries += 1
            last_err = RuntimeError(
                f"model {model or MODEL} returned empty content "
                f"(finish={finish}, reasoning_chars={len(rtext)}, "
                f"max_tokens={budget}, empty_try={empty_tries}/3)")
            print("EMPTY CONTENT, retrying:", last_err, flush=True)
            if empty_tries >= 3:
                raise last_err
            budget = min(budget * 2, 12000)
            system = system + " Answer directly with the final output only."
            continue
        except (TimeoutError, OSError) as e:
            # Silence watchdog tripped: >120s with no streamed bytes
            # (reasoning/content). Visible bounded retry, same model.
            last_err = RuntimeError(f"silence watchdog: {e}")
            print(f"SILENCE WATCHDOG ({label or '-'} thinking="
                  f"{bool(thinking)}): {e}; retry "
                  f"{attempt+1}/{max_http_retries}", flush=True)
            if attempt < max_http_retries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise last_err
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


def call_model(system, user, max_tokens=800, images=None, max_http_retries=6,
               thinking=True, label="", model=None):
    """Text agents: Ultra primary, VISIBLE sticky fallback to 3.5 Super
    on model failure (owner 2026-12-30). Explicit-model calls (vision
    judge) and image calls never reroute here - judge has its own
    visible ladder, attachment intake pins VISION_MODEL."""
    if model is not None or images:
        return _call_model_once(system, user, max_tokens, images=images,
                                max_http_retries=max_http_retries,
                                thinking=thinking, label=label, model=model)
    if MODEL_FALLBACK["active"] and MODEL != FALLBACK_MODEL:
        return _call_model_once(system, user, max_tokens,
                                max_http_retries=max_http_retries,
                                thinking=thinking, label=label,
                                model=FALLBACK_MODEL)
    try:
        return _call_model_once(system, user, max_tokens,
                                max_http_retries=max_http_retries,
                                thinking=thinking, label=label, model=MODEL)
    except Exception as e:
        if MODEL == FALLBACK_MODEL:
            raise
        MODEL_FALLBACK["active"] = True
        event = {"label": label or "-", "from": MODEL,
                 "to": FALLBACK_MODEL, "error": str(e)[:300],
                 "at": now()}
        MODEL_FALLBACK["events"].append(event)
        print(f"MODEL FALLBACK ({label or '-'}): {MODEL} failed: {e}; "
              f"switching VISIBLY to {FALLBACK_MODEL} for this and all "
              "remaining text-agent calls this run", flush=True)
        record_error("manager-app", "model-fallback",
                     f"{label or 'text agent'}: {MODEL} failed, switched "
                     f"to {FALLBACK_MODEL}",
                     str(e)[:200],
                     "visible sticky fallback to Nemotron 3.5 Super, "
                     "recorded in log/status/meta/registry",
                     "test_pipeline fallback wrapper test")
        return _call_model_once(system, user, max_tokens,
                                max_http_retries=max_http_retries,
                                thinking=thinking, label=label,
                                model=FALLBACK_MODEL)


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


def json_stage(system, user, required, gate, max_tokens=900, thinking=True, label=""):
    text = call_model(system, user, max_tokens, thinking=thinking, label=label)
    try:
        return parse_json_gate(text, required, gate)
    except Exception as e:
        print(f"{gate} gate failed ({e}); one bounded JSON repair call")
        text = call_model("Fix this into valid JSON only, no prose. "
                          f"Required fields: {required}",
                          text[:4000], max_tokens, thinking=thinking,
                          label=(label + "-json-repair") if label else "json-repair")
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



def fix_mockup(html, spec):
    """Deterministic mockup boilerplate repairs:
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



# --- Two-pass builder (owner 2026-12-29) ---------------------------------
# Pass 1: builder writes HTML/CSS only, validated (locked ids present,
# layout screenshot). Pass 2: builder writes JS only against the locked
# pass-1 HTML + packet + skill; pipeline assembles. Repairs are JS-only
# unless an HTML defect is proven, then pass-1 repair + fresh JS.
# Rationale: full-file builds kept inventing ids/functions/syntax errors
# (living-city runs); splitting structure from logic shrinks each call.

def extract_js(text):
    m = re.search(r"```(?:js|javascript)?\s*(.*?)```", text or "", re.S | re.I)
    if m and ("function" in m.group(1) or "document" in m.group(1)
              or "const " in m.group(1) or "let " in m.group(1)):
        return m.group(1).strip()
    t = (text or "").strip()
    return t if ("function" in t or "document" in t) else ""


def strip_scripts(html):
    html = re.sub(r"<script[^>]*>.*?</script>", "", html or "",
                  flags=re.S | re.I)
    return re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*')", "", html,
                  flags=re.I)


def assemble(pass1_html, js_code):
    base = strip_scripts(pass1_html)
    script = "<script>\n" + (js_code or "") + "\n</script>"
    if "</body>" in base.lower():
        i = base.lower().rfind("</body>")
        return base[:i] + script + base[i:]
    return base + script



def split_files(pass1_html, js_code):
    """Multi-file output contract (owner 2026-12-29, more complex apps):
    index.html + style.css + app.js, deterministically split from the
    two-pass output. CSS is extracted from <style> blocks, JS is pass 2.
    Gates/screenshot run on the assembled inline version (same code);
    publish ships the three files. Contract: index.html links style.css
    in <head> and loads app.js before </body>; no inline <style>/<script>
    logic remains. Returns dict filename->content."""
    css_parts = re.findall(r"<style[^>]*>(.*?)</style>", pass1_html or "",
                           re.S | re.I)
    css = "\n\n".join(c.strip() for c in css_parts).strip() + "\n"
    index = re.sub(r"<style[^>]*>.*?</style>", "", pass1_html or "",
                   flags=re.S | re.I)
    index = strip_scripts(index)
    link = '<link rel="stylesheet" href="style.css">'
    if "</head>" in index.lower():
        i = index.lower().find("</head>")
        index = index[:i] + link + "\n" + index[i:]
    else:
        index = link + "\n" + index
    script = '<script src="app.js"></script>'
    if "</body>" in index.lower():
        i = index.lower().rfind("</body>")
        index = index[:i] + script + "\n" + index[i:]
    else:
        index = index + "\n" + script + "\n"
    return {"index.html": index, "style.css": css,
            "app.js": (js_code or "").strip() + "\n"}


def multifile_problems(files):
    """Per-file contract gates for the split output."""
    problems = []
    idx, css, js = files.get("index.html",""), files.get("style.css",""), files.get("app.js","")
    if 'href="style.css"' not in idx:
        problems.append("index.html does not link style.css")
    if 'src="app.js"' not in idx:
        problems.append("index.html does not load app.js")
    if re.search(r"<style[^>]*>\s*\S", idx, re.I):
        problems.append("index.html still contains inline <style> logic")
    if re.search(r"<script(?![^>]*src=)[^>]*>\s*\S", idx, re.I):
        problems.append("index.html still contains inline <script> logic")
    if len(css.strip()) < 20:
        problems.append("style.css is empty/too small (CSS lost in split?)")
    if css.count("{") != css.count("}"):
        problems.append("style.css unbalanced braces")
    if len(js.strip()) < 50:
        problems.append("app.js is empty/too small")
    return problems


def js_incomplete(js):
    """Truncated JS detection: unbalanced brackets in code (strings and
    comments stripped). Pass-2 JS hit the token budget mid-file in
    living-city run 52518887049: 22.7k chars, SyntaxError unexpected
    end of input, and JS repairs rewrote the same oversized file."""
    code = _strip_js_noise(js or "")
    depth = {"{": 0, "(": 0, "[": 0}
    pairs = {"}": "{", ")": "(", "]": "["}
    for ch in code:
        if ch in depth:
            depth[ch] += 1
        elif ch in pairs:
            depth[pairs[ch]] -= 1
    return any(v > 0 for v in depth.values())


def continue_js(js):
    """Continue truncated JS from the cut point, bounded, no restart
    (same proven pattern as continue_html)."""
    for i in range(2):
        if not js_incomplete(js):
            return js
        print(f"JS truncated ({len(js)} chars); continuation {i+1}/2")
        more = call_model(
            "Continue this JavaScript exactly from the cut point. "
            "Output ONLY the continuation JS, no repetition, no HTML, "
            "close every open block. Keep it as short as possible.",
            f"JS ends with:\n{js[-1500:]}", 4000)
        more = extract_js(more) or re.sub(
            r"^```(?:js|javascript)?|```$", "", more.strip(), flags=re.M)
        js += "\n" + more
    return js

def pass1_problems(html, spec, locked_ids):
    problems = []
    if re.search(r"<script[^>]*>\s*\S", html or "", re.I):
        problems.append("pass1 HTML contains JavaScript logic; "
                        "pass 1 is HTML/CSS only, no <script> content")
    if re.search(r"\son\w+\s*=", html or "", re.I):
        problems.append("pass1 HTML contains inline event handlers; "
                        "wiring belongs to pass 2 JS")
    ids = set(extract_ids(html))
    missing = [i for i in (locked_ids or []) if i not in ids]
    if missing:
        problems.append(f"pass1 HTML missing locked mockup ids: {missing}; "
                        "every locked id must exist as an element")
    for prob in qa_gate(strip_scripts(html), spec, locked_ids):
        if "missing element ids" in prob or "undefined functions" in prob \
                or "syntax" in prob:
            continue  # JS-side gates, not pass 1
        problems.append(prob)
    return problems


HTML_DEFECT_MARKERS = (
    "pass1 HTML", "duplicate element ids", "missing viewport",
    "missing <title>", "dir=rtl", "identity:", "incomplete HTML",
    "no control visible", "below the fold", "none could be clicked",
    "no interactive element", "file too small",
    # Deterministic layout defects live in HTML/CSS (locked for JS-only
    # repair), so they must route to a pass-1 repair + fresh JS.
    "clipped text", "overlapping elements", "cut off horizontally")


def html_defect(problems):
    """True only when a defect is proven to live in the HTML/CSS, so a
    repair may touch pass 1. Everything else repairs JS only."""
    return any(any(m in prob for m in HTML_DEFECT_MARKERS)
               for prob in (problems or []))



VISUAL_MIN_SCORE = 6

# Visual-judge image ladder (503 safety screening): the judge call used
# to retry the SAME 720px JPEG (call_model max_http_retries=2) and then
# give up as SKIPPED. NVIDIA image safety screening 503s are payload-
# sensitive, so on a 503 the judge now retries with progressively
# smaller/lower-quality JPEGs instead of the identical bytes. Each
# variant is sent once (max_http_retries=1); the ladder IS the retry.
JUDGE_IMAGE_VARIANTS = ((720, 72), (480, 58), (320, 45))


def is_judge_503(exc):
    """True for an HTTP 503 from the vision call. Any 503 on an image
    request is treated as safety-screening-suspected (the body is not
    reliably labelled) and earns a smaller-JPEG retry; other errors
    (429/500/empty) do not shrink, they surface as before."""
    return bool(re.search(r"\b503\b", str(exc)))


def judge_image_data_uri(path, max_width, quality):
    """Encode one screenshot as a <=max_width JPEG data URI.
    Returns (uri, info) where info carries format/dimensions/byte size
    for logging. On encode failure (no Pillow, unreadable file) falls
    back to the raw PNG, exactly as before, but info["format"]="png"
    tells the caller the payload cannot shrink, so a 503 must not
    retry the identical bytes at the next ladder rung."""
    path = Path(path)
    try:
        import io
        from PIL import Image
        with Image.open(path) as opened:
            img = opened.convert("RGB")
        orig_w, orig_h = img.size
        if img.width > max_width:
            resample = getattr(getattr(Image, "Resampling", Image),
                               "LANCZOS", None)
            img = img.resize(
                (max_width,
                 max(1, round(img.height * max_width / img.width))),
                resample)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        return ("data:image/jpeg;base64,"
                + base64.b64encode(data).decode(),
                {"path": str(path), "format": "jpeg",
                 "width": img.width, "height": img.height,
                 "orig_width": orig_w, "orig_height": orig_h,
                 "bytes": len(data), "max_width": max_width,
                 "quality": quality})
    except Exception as e:
        print(f"judge image JPEG encode failed for {path} "
              f"({max_width}px/q{quality}), sending PNG fallback "
              f"(cannot shrink on 503): {e}", flush=True)
        data = path.read_bytes()
        return ("data:image/png;base64,"
                + base64.b64encode(data).decode(),
                {"path": str(path), "format": "png", "width": None,
                 "height": None, "orig_width": None, "orig_height": None,
                 "bytes": len(data), "max_width": max_width,
                 "quality": quality})


# Deterministic layout checks, run in Playwright BEFORE the vision
# judge (canvas pixel check below already existed; overlap/clipped
# were judge-only, so a 503-skipped judge meant they were never
# checked at all). The JS only collects bounding boxes + overflow
# metrics; layout_problems() below is pure Python so it is dry-testable
# without a browser. Thresholds are conservative (real breakage, not
# taste): the vision judge still owns polish.
LAYOUT_CHECK_JS = """() => {
  const sel = 'h1,h2,h3,h4,h5,h6,p,button,a,label,li,td,th,' +
              'input,select,textarea,[role=button]';
  const els = [...document.querySelectorAll(sel)].slice(0, 300);
  return els.map((e, idx) => {
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    let scrollableAncestor = false, clippedAncestor = false;
    for (let p = e.parentElement;
         p && p !== document.body && p !== document.documentElement;
         p = p.parentElement) {
      const pcs = getComputedStyle(p);
      if (/(auto|scroll)/.test(pcs.overflowX)) scrollableAncestor = true;
      if (/(hidden|clip)/.test(pcs.overflowX)) clippedAncestor = true;
    }
    const ancestors = [];
    els.forEach((o, j) => { if (j !== idx && o.contains(e)) ancestors.push(j); });
    return {
      idx, ancestors, tag: e.tagName.toLowerCase(),
      role: e.getAttribute('role') || '',
      text: (e.innerText || e.value || e.placeholder || '')
              .trim().replace(/\\s+/g, ' ').slice(0, 40),
      x: r.x, y: r.y, width: r.width, height: r.height,
      scrollWidth: e.scrollWidth, clientWidth: e.clientWidth,
      scrollHeight: e.scrollHeight, clientHeight: e.clientHeight,
      overflowX: cs.overflowX, overflowY: cs.overflowY,
      textOverflow: cs.textOverflow, position: cs.position,
      display: cs.display, visibility: cs.visibility,
      opacity: parseFloat(cs.opacity || '1'),
      pointerEvents: cs.pointerEvents,
      scrollableAncestor, clippedAncestor,
      viewportWidth: innerWidth, viewportHeight: innerHeight};
  });
}"""

_OVERLAP_TAGS = {"button", "a", "input", "select", "textarea",
                 "h1", "h2", "h3"}


def _box_label(b):
    text = str(b.get("text") or "").strip()
    return (f"<{b.get('tag', '?')}>"
            + (f" '{text[:40]}'" if text else ""))


def layout_problems(boxes, viewport_name="iphone"):
    """Overlap / clipped-text / cut-off-horizontally defects from
    LAYOUT_CHECK_JS boxes. Pure function (dry tests feed fake boxes).

    False-positive guards: ancestor/descendant pairs never count as
    overlap (button>span, label>input); fixed/sticky elements are
    exempt from overlap (headers, FABs, modals) and fixed from the
    cut-off check (drawers); fully off-screen elements are hidden
    drawers, not cut off; elements inside a scrollable or clipping
    ancestor (carousels) are exempt from cut-off; text-overflow:
    ellipsis and scrollable form fields are intentional clipping."""
    visible = []
    for b in boxes or []:
        try:
            x, y = float(b.get("x") or 0), float(b.get("y") or 0)
            w = float(b.get("width") or 0)
            h = float(b.get("height") or 0)
            opacity = float(b.get("opacity", 1))
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0 or opacity <= 0.05:
            continue
        if b.get("display") == "none" or \
                b.get("visibility") in ("hidden", "collapse"):
            continue
        visible.append({**b, "x": x, "y": y, "width": w, "height": h})
    vw = next((float(b["viewportWidth"]) for b in visible
               if b.get("viewportWidth")), 0)
    vh = next((float(b["viewportHeight"]) for b in visible
               if b.get("viewportHeight")), 0)

    overlap = []
    cand = [b for b in visible
            if (b.get("tag") in _OVERLAP_TAGS
                or b.get("role") == "button")
            and b.get("position") not in ("fixed", "sticky")
            and b.get("pointerEvents") != "none"
            and (not vh or (b["y"] < vh and b["y"] + b["height"] > 0))]
    for i in range(len(cand)):
        if len(overlap) >= 3:
            break
        for j in range(i + 1, len(cand)):
            a, c = cand[i], cand[j]
            if a.get("idx") in (c.get("ancestors") or []) or \
                    c.get("idx") in (a.get("ancestors") or []):
                continue
            ix = (min(a["x"] + a["width"], c["x"] + c["width"])
                  - max(a["x"], c["x"]))
            iy = (min(a["y"] + a["height"], c["y"] + c["height"])
                  - max(a["y"], c["y"]))
            if ix <= 0 or iy <= 0:
                continue
            area = ix * iy
            smaller = min(a["width"] * a["height"],
                          c["width"] * c["height"])
            if area > 300 and area > 0.35 * smaller:
                overlap.append(
                    f"layout ({viewport_name}): overlapping elements "
                    f"{_box_label(a)} and {_box_label(c)} overlap by "
                    f"{round(100 * area / smaller)}% of the smaller "
                    "element; fix layout/z-index so text and controls "
                    "do not overlap")
                if len(overlap) >= 3:
                    break

    clipped, beyond = [], []
    for b in visible:
        text = str(b.get("text") or "").strip()
        if text and b.get("tag") not in ("input", "textarea", "select") \
                and b.get("textOverflow") != "ellipsis":
            sw, cw = b.get("scrollWidth") or 0, b.get("clientWidth") or 0
            sh, ch = b.get("scrollHeight") or 0, b.get("clientHeight") or 0
            if sw > cw + 4 and b.get("overflowX") in ("hidden", "clip"):
                clipped.append(
                    f"layout ({viewport_name}): clipped text in "
                    f"{_box_label(b)} (content {sw}px wide in a {cw}px "
                    "box, overflow hidden); widen, wrap, or shrink the "
                    "font so the full text is visible")
            elif sh > ch + 4 and b.get("overflowY") in ("hidden", "clip"):
                clipped.append(
                    f"layout ({viewport_name}): clipped text in "
                    f"{_box_label(b)} (content {sh}px tall in a {ch}px "
                    "box, overflow hidden); give it height or let it "
                    "wrap so the full text is visible")
        if vw and not b.get("scrollableAncestor") \
                and not b.get("clippedAncestor") \
                and b.get("position") != "fixed":
            right = b["x"] + b["width"]
            visible_w = min(right, vw) - max(b["x"], 0)
            if visible_w > 8 and (b["x"] < -8 or right > vw + 8):
                beyond.append(
                    f"layout ({viewport_name}): {_box_label(b)} is "
                    f"cut off horizontally (x={round(b['x'])}, "
                    f"right={round(right)}, viewport {round(vw)}px); "
                    "fix width/position so nothing is cut off at the "
                    "screen edge")
    return (overlap + clipped[:4] + beyond[:4])[:6]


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
    Deterministic layout checks (overlap/clipped/cut-off, bounding
    boxes) run on both viewports before the vision judge, so they are
    checked even when the judge 503-skips. With interact=True (built
    app, not mockup): after the screenshot, click visible buttons +
    canvas like a user, collect runtime errors, re-check layout, and
    pixel-check canvases are not blank. Returns
    (paths, console_errors, interaction_problems)."""
    from playwright.sync_api import sync_playwright
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    errors, paths, problems = [], [], []

    def collect_layout(page, name):
        try:
            found = layout_problems(page.evaluate(LAYOUT_CHECK_JS), name)
        except Exception as e:
            print(f"layout check ({name}) failed (noted, not fatal):", e)
            return
        print(f"layout check ({name}):", found or "ok")
        for p in found:
            if p not in problems:
                problems.append(p)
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
            collect_layout(page, name)  # pre-click state = judged shot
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
                    collect_layout(page, name)  # deduped vs pre-click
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
    On a 503 (safety screening suspected) retries down the
    JUDGE_IMAGE_VARIANTS ladder with smaller/lower-quality JPEGs,
    logging each variant's per-image and total byte sizes; the variant
    that answered is recorded in the verdict. Raises on vision failure
    after the ladder; caller marks SKIPPED, never passed."""
    all_paths = list(shot_paths)
    mockup_note = ""
    if mockup_path and Path(mockup_path).exists():
        all_paths.append(mockup_path)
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
    attempts, text, last_err = [], None, None
    judge_model_used = None
    # Primary 3.5 Super VL full ladder; fallback model gets the largest
    # variant only (bounded requests). Every switch is logged + recorded.
    model_variants = [(JUDGE_MODELS[0], v) for v in JUDGE_IMAGE_VARIANTS] + \
        [(m, JUDGE_IMAGE_VARIANTS[0]) for m in JUDGE_MODELS[1:]]
    for vi, (judge_model, (max_width, quality)) in enumerate(model_variants):
        images, infos = [], []
        for p in all_paths:
            uri, info = judge_image_data_uri(p, max_width, quality)
            images.append(uri)
            infos.append(info)
        total = sum(i["bytes"] for i in infos)
        attempts.append({"model": judge_model, "max_width": max_width,
                         "quality": quality, "total_bytes": total})
        print(f"visual judge variant {vi + 1}/{len(model_variants)} "
              f"model={judge_model}: "
              f"max_width={max_width} quality={quality} "
              f"total_bytes={total} images=" + ", ".join(
                  f"{Path(i['path']).name}:{i['format']} "
                  f"{i['width']}x{i['height']} {i['bytes']}B"
                  for i in infos), flush=True)
        variant_prompt = prompt
        if max_width < JUDGE_IMAGE_VARIANTS[0][0]:
            variant_prompt += (
                f"\nNote: images were downscaled to <= {max_width}px "
                "wide for transport after a screening error; judge "
                "layout, colors, overlap and structure, and do not "
                "penalize small-text sharpness you cannot resolve.")
        try:
            # One HTTP try per variant: the shrink ladder replaces the
            # old same-payload retry, so a 503 never resends identical
            # bytes (and never burns a duplicate request).
            text = call_model(
                "You are the visual QA tester and critic. You look "
                "at real screenshots and judge the rendered result, "
                "not code. You advise and gate on looks/spec match.",
                variant_prompt, 700, images=images, max_http_retries=1,
                label="visual-judge", model=judge_model, thinking=False)
            judge_model_used = judge_model
            if judge_model != JUDGE_MODELS[0]:
                print(f"VISUAL JUDGE FALLBACK USED (visible, not silent): "
                      f"{judge_model} after {JUDGE_MODELS[0]} failed")
            break
        except Exception as e:
            last_err = e
            if not is_judge_503(e):
                raise
            if not all(i["format"] == "jpeg" for i in infos):
                raise RuntimeError(
                    "visual judge 503 and JPEG shrink unavailable "
                    f"(PNG fallback, {total} bytes); not retrying the "
                    f"same payload: {e}") from e
            if vi == len(model_variants) - 1:
                raise RuntimeError(
                    "visual judge failed on all models/variants " + ", ".join(
                        f"{a['model']} {a['max_width']}px/q{a['quality']}"
                        f"={a['total_bytes']}B" for a in attempts)
                    + f"; last error: {e}") from e
            nxt_model, nxt = model_variants[vi + 1]
            print(f"visual judge 503 at {judge_model} "
                  f"{max_width}px/q{quality} ({total}B); retrying "
                  f"{nxt_model} {nxt[0]}px/q{nxt[1]} (visible fallback)",
                  flush=True)
    if text is None:  # ladder exhausted without raising (defensive)
        raise last_err or RuntimeError("visual judge produced no text")
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise RuntimeError("visual judge returned no JSON: " + (text or "")[:200])
    verdict = json.loads(m.group(0))
    score = float(verdict.get("score", 0))
    defects = [str(d)[:200] for d in verdict.get("defects") or []]
    verdict = {"score": score, "defects": defects,
               "critique": str(verdict.get("critique", ""))[:300],
               "console_errors": console_errors[:5],
               "screenshots": [str(p) for p in shot_paths],
               "image_variant": attempts[-1],
               "image_attempts": attempts,
               "judge_model": judge_model_used,
               "judge_fallback_used": judge_model_used != JUDGE_MODELS[0]}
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


GENRE_KEYWORDS = [
    ("canvas-simulation", ("simulation", "simulate", "evolution", "city",
     "ecosystem", "agents", "סימולציה", "אבולוציה", "עיר", "תושבים",
     "יצורים", "מעבדה")),
    ("game", ("game", "play", "arcade", "puzzle", "משחק", "שחק")),
    ("dashboard", ("dashboard", "stats", "analytics", "chart", "tracker",
     "דשבורד", "סטטיסטיקה", "גרף", "מעקב")),
    ("form-tool", ("calculator", "converter", "form", "planner", "tool",
     "מחשבון", "ממיר", "טופס", "מתכנן", "כלי")),
]

def select_skills(text):
    """Genre skill packs loaded selectively (owner 2026-12-29): only the
    relevant pack (+ hebrew-rtl for Hebrew) enters designer/builder
    prompts, never the whole library. Large context is not a reason to
    dilute attention with irrelevant instructions."""
    low = (text or "").lower()
    genre = next((g for g, words in GENRE_KEYWORDS
                  if any(w in low for w in words)), None)
    names = [genre] if genre else []
    if any("\u0590" <= ch <= "\u05ff" for ch in text or ""):
        names.append("hebrew-rtl")
    packs = []
    for n in names:
        f = ROOT / "skills" / f"{n}.md"
        if f.exists():
            packs.append(f.read_text()[:4500])
    return names, ("\n\n".join(packs))


def load_skill_packs(names):
    packs = []
    for n in names:
        f = ROOT / "skills" / f"{n}.md"
        if f.exists():
            packs.append(f.read_text()[:4500])
    return "\n\n".join(packs)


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
        call_model("Reply with OK only.", "ping", 2000, thinking=True,
                   label="life-probe")
        print(f"life-probe OK: primary={MODEL} "
              f"fallback_active={MODEL_FALLBACK['active']}")


        # --- Deterministic orchestrator plan step (RESEARCH.md) ---
        # Planner (high thinking) fills a typed plan; deterministic
        # schema validation gates it. Invalid = visible stop. Stub
        # types (android-apk/rust/godot) and unknown: plan recorded,
        # Ohad asked on the issue, NEVER silently built as web.
        mark("researcher", "working", "מתכנן: תוכנית מובנית לפני בנייה")
        explicit = orch.explicit_type(TITLE, BODY)
        plan_prompt = (
            "You are the planner of a deterministic software factory. "
            "Output ONLY a JSON object with exactly these fields: "
            '{"project_type": "web"|"game-web"|"android-apk"|"rust"|'
            '"godot"|"unknown", "genre_skill": "canvas-simulation"|'
            '"game"|"dashboard"|"form-tool"|null, '
            '"acceptance_tests": [4-7 concrete observable checks], '
            '"implementation_order": [2-12 ordered steps], '
            '"risks": [strings], "estimated_requests": int, '
            '"rationale": str}. '
            "web = website/web app (fully supported). game-web = "
            "browser canvas game (supported, web pipeline). "
            "android-apk = native Android app, supported ONLY when the "
            "issue explicitly says Type: android-apk. rust/godot = "
            "NOT yet supported; say so, never relabel as web. unknown = you "
            "cannot classify confidently. A request that merely runs "
            "in a browser on a phone/tablet is web, not android-apk. "
            "Web output contract: index.html + style.css + app.js "
            "(multi-file, no bundler/framework). "
            "estimated_requests: model calls for the whole build, "
            "typically 6-15. No code, no prose outside the JSON.")
        plan_user = (f"Request title: {TITLE}\nDestination: "
                     f"{describe(dest)}\n"
                     + (f"Explicit Type constraint from issue: {explicit} "
                        "(project_type MUST equal this)\n" if explicit else "")
                     + f"\n{BODY[:6000]}"
                     + (f"\n\nEXTRA EMPHASIS (boss instruction): {EXTRA}"
                        if EXTRA else ""))
        plan_required = ["project_type", "acceptance_tests",
                         "implementation_order", "estimated_requests",
                         "rationale"]
        plan = json_stage(plan_prompt, plan_user, plan_required,
                          "plan", max_tokens=20000, thinking=True,
                          label="planner")
        problems = orch.validate_plan(plan, explicit)
        if problems:
            # One concrete-feedback repair (self-debugging evidence),
            # then a visible stop. No silent fixing, no guessing.
            print("plan schema invalid:", problems)
            plan = json_stage(
                plan_prompt + " Your previous plan was invalid: "
                + "; ".join(problems) + ". Fix exactly those problems.",
                plan_user + "\n\nPrevious invalid plan:\n"
                + json.dumps(plan, ensure_ascii=False)[:3000],
                plan_required, "plan-repair",
                max_tokens=20000, thinking=True, label="planner-repair")
            problems = orch.validate_plan(plan, explicit)
        if problems:
            raise RuntimeError(
                "orchestrator plan invalid after one repair, visible "
                "stop (no build): " + "; ".join(problems))
        PLAN["plan"] = plan
        print("PLAN:", json.dumps(plan, ensure_ascii=False))
        # Record the plan in the repo (event stream), stub or not.
        plans_dir = ROOT / "plans"
        plans_dir.mkdir(exist_ok=True)
        plan_path = plans_dir / f"issue-{ISSUE or 'unknown'}.json"
        plan_path.write_text(json.dumps(
            {"issue": int(ISSUE) if ISSUE.isdigit() else None,
             "task": task, "recorded": now(), "plan": plan,
             "pipeline": orch.pipeline_for(plan["project_type"], explicit)},
            ensure_ascii=False, indent=1))
        if orch.pipeline_for(plan["project_type"], explicit) is None:
            comment(orch.stub_comment(plan))
            mark("researcher", "failed",
                 f"סוג {plan['project_type']}: stub, ממתין לאוהד")
            commit(["status.json", f"plans/{plan_path.name}"],
                   f"plan recorded, stub stop {plan['project_type']} "
                   f"issue #{ISSUE}")
            raise RuntimeError(
                f"project type {plan['project_type']} is a visible "
                "stub/unknown: plan recorded in plans/, Ohad asked on "
                "the issue, not built as web")
        comment(orch.plan_comment(plan, REQUESTS["count"],
                                  BUCKET.limit_rpm))
        commit(["status.json", f"plans/{plan_path.name}"],
               f"plan recorded {plan['project_type']} issue #{ISSUE}")
        mark("researcher", "working",
             f"תוכנית: {plan['project_type']}, קורא קבצים מצורפים")

        if plan["project_type"] == "android-apk":
            # Explicit Type: android-apk only (pipeline_for gated it).
            mark("researcher", "working", "מפרט APK")
            spec = json_stage(
                "You are the researcher for a native Android app. Output "
                'ONLY JSON: {"name": str, "goal": str, "core_feature": str, '
                '"features": [str], "acceptance_tests": [str], '
                '"language": "he"|"en"}. No code.',
                f"Plan: {json.dumps(plan, ensure_ascii=False)}\n"
                f"Request: {TITLE}\n\n{BODY[:6000]}"
                + (f"\n\nEXTRA EMPHASIS: {EXTRA}" if EXTRA else ""),
                ["name", "goal", "core_feature", "features"], "apk-spec",
                max_tokens=20000, thinking=True, label="researcher")
            mark("researcher", "done", "מפרט APK מוכן")
            mark("designer", "done", "APK: אין מוקאפ, UI תוכנתי בקוטלין")
            code, problems = "", ["not built yet"]
            for attempt in range(3):
                mark("lead", "working",
                     "בונה MainActivity.kt" if attempt == 0
                     else f"תיקון APK {attempt}")
                instr = ("Build the complete app now." if attempt == 0 else
                         "REPAIR: fix exactly these problems, return the "
                         f"complete corrected file: {problems}\n"
                         f"Previous code:\n{code[:9000]}")
                text = call_model(
                    "You are the lead builder for a native Android app.",
                    apkmod.PROMPT_RULES + "\n\nSpec: "
                    + json.dumps(spec, ensure_ascii=False)
                    + "\nAcceptance tests: "
                    + str(spec.get("acceptance_tests", []))
                    + f"\nLessons:\n{lessons()}\n\n" + instr,
                    20000, max_http_retries=2, thinking=True,
                    label="apk-builder")
                code = apkmod.extract_kotlin(text)
                problems = apkmod.kotlin_problems(code)
                files = apkmod.project_files(spec.get("name", task), code)
                if not problems:
                    mark("tester", "working", "קומפילציית APK (gradle)")
                    ok, log, apk_path = apkmod.compile_apk(
                        files, ROOT / "build-output" / "apk-project")
                    print("APK compile:", ok, log[-1500:])
                    if ok:
                        problems = []
                        break
                    problems = [f"gradle assembleDebug failed: {log[-1200:]}"]
                mark("tester", "failed", "; ".join(problems)[:80])
            if problems:
                raise RuntimeError("APK gate failed after repairs: "
                                   + "; ".join(problems)[:500])
            mark("lead", "done", "APK בנוי")
            mark("tester", "done", "קומפילציה עברה, שופט ויזואלי לא חל על APK")
            mark("critic", "done", "APK: ביקורת קומפילציה, לא ויזואלית")
            out = ROOT / "build-output"
            out.mkdir(exist_ok=True)
            for rel, content in files.items():
                target = out / "app-files" / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            (out / "meta.json").write_text(json.dumps(
                {"slug": slug, "task": task, "destination": dest,
                 "project_type": "android-apk", "explicit_apk": True,
                 "existing_app": False, "critic_skipped": False,
                 "visual_skipped": False,
                 "judge_status": "not applicable (APK compile gate)",
                 "files": sorted(files), "agent_results": results,
                 "requests": REQUESTS["count"], "plan": plan,
                 "model": {"primary": MODEL, "fallback": FALLBACK_MODEL,
                           "fallback_active": MODEL_FALLBACK["active"],
                           "fallback_events": MODEL_FALLBACK["events"]},
                 "rate": {**BUCKET.snapshot(),
                          "peak_rpm": REQUESTS["peak_rpm"]},
                 "spec": json.dumps(spec, ensure_ascii=False, indent=1),
                 "design": "programmatic Kotlin UI, no mockup",
                 "critique": "APK compile gate passed; no visual judge "
                             "for APK (marked, not a silent pass)."},
                ensure_ascii=False))
            set_status(task, states)
            commit(["status.json", "registry/errors.json"],
                   f"build done APK {slug} from issue #{ISSUE}")
            print("BUILD OK APK", slug, "requests:", REQUESTS["count"])
            return 0

        existing_html, existing_note = (None, "")
        if dest["mode"] == "existing":
            existing_html, existing_note = fetch_existing_index(dest["repo"])
            print("destination:", describe(dest), "|", existing_note)

        attach_summary, attach_warnings = "", []
        images, pdf_texts, attach_warnings = att.collect(BODY)
        if images or pdf_texts:
            try:
                attach_summary = call_model(
                    "You are the vision intake of a software factory. You read "
                    "the boss's attachments so the builder does not have to guess.",
                    att.summary_prompt(TITLE, pdf_texts, len(images)),
                    1200, images=images or None, model=VISION_MODEL,
                    thinking=False, label="vision-intake")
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

        # Genre skill from the validated plan (keyword selection is
        # only a fallback if the planner named none); hebrew-rtl is
        # added deterministically for Hebrew requests.
        if plan.get("genre_skill"):
            skill_names = [plan["genre_skill"]]
            if any("\u0590" <= ch <= "\u05ff" for ch in TITLE + BODY):
                skill_names.append("hebrew-rtl")
            skill_text = load_skill_packs(skill_names)
        else:
            skill_names, skill_text = select_skills(TITLE + "\n" + BODY)
        print("genre skills loaded (selective, plan-driven):", skill_names)
        skill_block = (f"Genre skill pack(s) {skill_names} - follow "
                       f"them:\n{skill_text}\n\n" if skill_text else "")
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
                f"Genre skills selected: {skill_names}. Set genre to the "
                f"primary one.\nOrchestrator plan (binding): "
                f"{json.dumps(plan, ensure_ascii=False)}\n"
                "Your acceptance_tests MUST include the plan's "
                "acceptance_tests (you may add at most 2).\n"
                f"Request title: {TITLE}\nDestination: {describe(dest)}\n"
                f"Existing app: {existing_note}\n\n{BODY[:6000]}"
                + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else "")
                + (f"\n\nAttachment summary:\n{attach_summary[:4000]}"
                   if attach_summary else ""),
                ["name", "goal", "core_feature", "features"], "spec",
                max_tokens=20000, thinking=True, label="researcher")
        def do_design():
            return call_model(
                "You are the designer. Output ONLY a complete static "
                "HTML/CSS mockup (REFERENCE ONLY): layout, colors, typography, "
                "realistic sample content, mobile-first, Hebrew RTL if "
                "the request is Hebrew, <title> and viewport meta. "
                "NO JavaScript at all. Restrained colors, no "
                "gradients/glow, no generic AI-slop cards. This mockup is "
                "the visual reference target: the builder writes HTML/CSS (pass 1) then JS "
                "(pass 2) to match it. Make "
                "it look like a finished polished product with sample "
                "values everywhere. Canvas elements get explicit CSS "
                "width/height. Canvas must never overlay controls: "
                "panels/buttons get position relative + z-index above "
                "canvas. "
                "CRITICAL: give EVERY element the app will need a unique "
                "descriptive camelCase id attribute: canvas, every button, "
                "slider, select, stat value, chart, panel, modal, list. "
                "These ids become the locked id contract for the builder's "
                "full file; an element without an id cannot be "
                "wired up later. AFTER the HTML, add an HTML comment "
                "<!-- BUILDER PACKET ... --> with very detailed "
                "instructions for a builder that does not think: exact "
                "layout measurements, id list with roles, exact color "
                "values used, forbidden patterns, edge cases. "
                "For canvas genres the packet MUST contain a SCENE "
                "CONTRACT section: exact palette (hex, no default "
                "beige/brown), grid cell size and coordinates for "
                "every placed entity, non-overlap rule with minimum "
                "spacing, roads/paths between entities, building "
                "construction (wall color, distinct roof color, "
                "windows, shadow offset), figure design (body+head, "
                "color by state, never one identical circle), label "
                "rules (only above a size threshold, never clipped), "
                "and z-order. The builder "
                "receives it verbatim and only executes.",
                skill_block + f"Orchestrator plan: "
                f"{json.dumps(plan, ensure_ascii=False)}\n"
                f"Request title: {TITLE}\n\n{BODY[:4000]}"
                + (f"\n\nEXTRA EMPHASIS (boss instruction): {EXTRA}" if EXTRA else ""),
                24000, thinking=True, label="designer")
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_spec, f_mock = ex.submit(do_research), ex.submit(do_design)
            spec = f_spec.result()
            mockup_html = extract_html(f_mock.result())
        designer_packet = ""
        _pm = re.search(r"<!--\s*BUILDER PACKET(.*?)-->", mockup_html or "", re.S)
        if _pm:
            designer_packet = _pm.group(1).strip()[:6000]
            mockup_html = mockup_html.replace(_pm.group(0), "")
        print("designer packet chars:", len(designer_packet),
              "researcher packet chars:",
              len(str(spec.get("builder_packet", ""))))
        if mockup_html:
            mockup_html = fix_mockup(mockup_html, spec)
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

        # Two-pass builder (owner 2026-12-29): pass 1 HTML/CSS only,
        # validated; pass 2 JS only against locked pass-1 HTML; the
        # pipeline assembles. Repairs JS-only unless HTML defect proven.
        packet_block = (
            "=== BUILDER INSTRUCTION PACKET (verbatim from the thinking "
            "researcher+designer; you do not decide, you execute "
            "exactly) ===\n"
            f"[Researcher packet]\n{spec.get('builder_packet','')}\n\n"
            f"[Designer packet]\n{designer_packet}\n\n")
        mockup_img = None
        if mockup_shot and Path(mockup_shot).exists():
            mockup_img = ["data:image/png;base64," + base64.b64encode(
                Path(mockup_shot).read_bytes()).decode()]

        # OpenCode lead builder (owner 2026-12-29): coding-agent loop
        # in an isolated workspace OUTSIDE this repo. NVIDIA secret
        # only, scrubbed env (no GitHub token), edit allowlist =
        # index.html/style.css/app.js, steps/time budgets. It reads
        # context/ (spec, packet, mockup, skills, lessons), writes
        # the three files, self-checks with node --check, and our
        # gates/judge below judge the result exactly as before.
        oc_ws = Path("/tmp/manager-opencode-workspace")
        oc_ctx = oc_ws / "context"
        oc_ctx.mkdir(parents=True, exist_ok=True)
        (oc_ctx / "spec.json").write_text(
            json.dumps(spec, ensure_ascii=False, indent=1))
        (oc_ctx / "plan.json").write_text(
            json.dumps(plan, ensure_ascii=False, indent=1))
        (oc_ctx / "packet.md").write_text(packet_block[:9000])
        (oc_ctx / "mockup.html").write_text((mockup_html or "")[:9000])
        (oc_ctx / "skills.md").write_text(skill_block[:7000])
        (oc_ctx / "lessons.md").write_text(lessons()[:4000])
        if existing_html:
            (oc_ctx / "existing-index.html").write_text(existing_html)
        if attach_summary:
            (oc_ctx / "attachments.md").write_text(attach_summary[:6000])

        def oc_prompt(instruction):
            return (
                "You are the lead builder of a software factory. Build "
                "a complete multi-file web app in THIS directory: "
                "exactly index.html + style.css + app.js. You may edit "
                "ONLY those three files. Read context/spec.json, "
                "context/plan.json, context/packet.md, "
                "context/mockup.html (visual target), context/skills.md "
                "and context/lessons.md first.\n"
                "Contract: index.html links style.css in <head> and "
                "loads app.js before </body>; no inline <style>/<script> "
                "logic; no frameworks, no bundler, no external assets "
                "or APIs. Mobile-first iPhone viewport, controls "
                "visible and touchable in the first viewport, Hebrew "
                "RTL if spec language=he, <title> + viewport meta.\n"
                + (ID_RULE + f"Locked ids, EVERY one must exist as an "
                   f"element and be wired in app.js: {locked_ids}\n"
                   if locked_ids else
                   "Give every canvas/button/slider/stat/panel a unique "
                   "descriptive camelCase id and wire every one.\n")
                + FUNCTION_RULE + "\n"
                "Define every function you call; reference only element "
                "ids that exist in index.html. Wire EVERY control, "
                "update every stat with live values, animation via "
                "requestAnimationFrame, canvas sized from "
                "clientWidth/clientHeight with resize handling. "
                "Realistic sample content everywhere; never show NaN, "
                "undefined, or empty charts.\n"
                f"Acceptance tests (must pass in rendered page): "
                f"{spec.get('acceptance_tests', [])}\n"
                f"Implementation order: "
                f"{plan.get('implementation_order', [])}\n"
                "Write index.html FIRST, then style.css, then app.js, "
                "one file per step; do not spend steps summarizing "
                "context. Before finishing: run exactly "
                "`node --check app.js` as a single command, re-read "
                "your three files, and verify every getElementById / "
                "querySelector('#id') in app.js exists in index.html "
                "and every called function is defined. Fix what you "
                "find. Then stop. Do not create any other file.\n"
                + instruction
                + (f"\nEXTRA EMPHASIS (boss instruction): {EXTRA}"
                   if EXTRA else ""))

        pass1_html, js_code, html = "", "", ""
        app_files = {}
        oc_stats_all = []
        oc_session = None
        builder_model = FALLBACK_MODEL if MODEL_FALLBACK["active"] else MODEL
        problems = ["not built yet"]
        defect_history = []
        visual_verdict, visual_skipped, visual_repairs = {}, False, 0
        empty_retry_used = False
        for attempt in range(4):  # initial + max 2 repairs + 1 empty retry
            mark("lead", "working",
                 "OpenCode בונה" if attempt == 0
                 else f"OpenCode תיקון {attempt}")
            if attempt == 0:
                instr = "Build the complete app now."
                if existing_html:
                    instr += (" UPDATE pinned to the existing app in "
                              "context/existing-index.html: same identity, "
                              "keep its structure/ids, smallest change "
                              "that satisfies the request.")
            else:
                instr = (
                    "REPAIR ROUND: the factory gates found these "
                    f"problems, in priority order: {problems}\n"
                    f"Already-targeted defects, do not regress: "
                    f"{defect_history}\nFix the FIRST/most important "
                    "problem with one focused change, keep everything "
                    "else working, re-run node --check app.js and the "
                    "id/function self-check, then stop.")
            try:
                stats = ocb.run_opencode(
                    oc_prompt(instr), oc_ws, builder_model, API_KEY,
                    steps=ocb.DEFAULT_STEPS if attempt == 0
                    else ocb.REPAIR_STEPS,
                    session_id=oc_session)
            except Exception as e:
                if builder_model == FALLBACK_MODEL:
                    raise
                failed_steps = getattr(e, "stats", {}).get("steps", 0)
                with _PACE_LOCK:
                    REQUESTS["count"] += failed_steps
                MODEL_FALLBACK["active"] = True
                MODEL_FALLBACK["events"].append(
                    {"label": "builder", "from": builder_model,
                     "to": FALLBACK_MODEL, "error": str(e)[:300],
                     "at": now()})
                print(f"MODEL FALLBACK (builder): {builder_model} failed: "
                      f"{e}; switching VISIBLY to {FALLBACK_MODEL} "
                      "(same workspace, fresh session)", flush=True)
                record_error("manager-app", "model-fallback",
                             f"builder: {builder_model} failed, switched "
                             f"to {FALLBACK_MODEL}",
                             str(e)[:200],
                             "visible sticky fallback to Nemotron 3.5 "
                             "Super, recorded in log/status/meta/registry",
                             "test_opencode_builder + fallback wrapper test")
                builder_model = FALLBACK_MODEL
                oc_session = None
                stats = ocb.run_opencode(
                    oc_prompt(instr + "\nNOTE: the previous builder model "
                              "failed mid-run; continue from the files "
                              "already in the workspace."),
                    oc_ws, builder_model, API_KEY,
                    steps=ocb.DEFAULT_STEPS if attempt == 0
                    else ocb.REPAIR_STEPS,
                    session_id=None)
            stats["model"] = builder_model
            stats["model_fallback_used"] = MODEL_FALLBACK["active"]
            oc_session = stats.get("session_id") or oc_session
            oc_stats_all.append(stats)
            with _PACE_LOCK:
                REQUESTS["count"] += stats["steps"]
                REQUESTS["stamps"].extend(
                    [time.time()] * stats["steps"])
            print("opencode attempt", attempt, stats)
            oc_problems, app_files = ocb.validate_workspace(oc_ws)
            js_code = app_files.get("app.js", "")
            index_html = app_files.get("index.html", "")
            css_code = app_files.get("style.css", "")
            # Assembled inline version for gates/screenshot (same code).
            html = re.sub(r'<link[^>]*href="style\.css"[^>]*>',
                          "<style>\n" + css_code + "\n</style>",
                          index_html, flags=re.I)
            if "<style>" not in html:
                html = html.replace("</head>",
                                    "<style>\n" + css_code
                                    + "\n</style></head>", 1)
            html = assemble(html, js_code)
            pass1_html = html
            mark("tester", "working",
                 f"בדיקה {attempt + 1} מכנית, אז ויזואלית")
            cand = ROOT / "build-output" / "screenshots"
            cand.mkdir(parents=True, exist_ok=True)
            (cand / "candidate.html").write_text(html)
            (cand / "candidate.js").write_text(js_code)
            problems = oc_problems + multifile_problems(app_files) \
                + qa_gate(html, spec, locked_ids)
            if not js_code.strip():
                problems = ["opencode produced no JavaScript"] + problems
            shot_paths, console_errors = [], []
            if not problems:
                try:
                    shot_paths, console_errors, interact_problems = \
                        screenshot_html(html, cand, interact=True)
                    problems = problems + interact_problems
                except Exception as e:
                    shot_paths, console_errors = [], \
                        [f"screenshot failed: {e}"]
                    print("screenshot capture failed:", e)
            js_errors = [e for e in console_errors
                         if "favicon" not in e.lower()]
            if js_errors:
                problems = problems + [
                    f"runtime JS errors in rendered page: {js_errors[:3]}"]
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
            if not app_files and not empty_retry_used:
                # Attempt produced nothing (model length limit while
                # reading context, run 52588512246): one free retry,
                # does not consume a repair round.
                empty_retry_used = True
                print("opencode produced no files; free retry")
                continue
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
        # Multi-file contract: OpenCode wrote the three files
        # directly; per-file gates re-checked here before publish.
        mf = multifile_problems(app_files)
        if mf:
            raise RuntimeError("multi-file contract failed: " + "; ".join(mf))
        print("multi-file output:", {k: len(v) for k, v in app_files.items()})
        # Whitelist: builder output is app files only, never platform files.
        for fname, content in app_files.items():
            (out / fname).write_text(content)
        (out / "meta.json").write_text(json.dumps(
            {"slug": slug, "task": task, "destination": dest,
             "existing_app": bool(existing_html), "critic_skipped": critic_skipped,
             "visual_qa": visual_verdict, "visual_skipped": visual_skipped,
             "visual_repairs": visual_repairs, "locked_ids": locked_ids,
             "mockup_reference": True, "builder_opencode": True,
             "opencode": oc_stats_all,
             "files": sorted(app_files), "project_type": plan["project_type"], "skills": skill_names,
             "agent_results": results, "requests": REQUESTS["count"],
             "model": {"primary": MODEL, "fallback": FALLBACK_MODEL,
                       "fallback_active": MODEL_FALLBACK["active"],
                       "fallback_events": MODEL_FALLBACK["events"]},
             "plan": plan,
             "judge_status": ("skipped" if visual_skipped else
                              f"ran, score {visual_verdict.get('score')}/10"),
             "rate": {**BUCKET.snapshot(),
                      "peak_rpm": REQUESTS["peak_rpm"]},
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
        plan_note = (f"\nסוג פרויקט בתוכנית: {PLAN['plan']['project_type']}"
                     if PLAN["plan"] else "")
        comment(f"הבנייה נכשלה ועצרה בצורה גלויה.\n\nשגיאה: `{e}`\n"
                f"בקשות מודל: {REQUESTS['count']} "
                f"(שיא קצב {REQUESTS['peak_rpm']}/דקה מתוך "
                f"{BUCKET.limit_rpm}).{plan_note}\n"
                "השגיאה נרשמה במרשם. אין fallback שקט למודל אחר.")
        print("FAILED:", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
