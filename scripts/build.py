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
import json, os, re, subprocess, sys, time, urllib.error, urllib.request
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
    """40 RPM free-tier pacing: >=1.6s between model requests."""
    wait = 1.6 - (time.time() - REQUESTS["last"])
    if wait > 0:
        time.sleep(wait)
    REQUESTS["last"] = time.time()
    REQUESTS["count"] += 1


def call_model(system, user, max_tokens=800, images=None):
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
    for attempt in range(6):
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
            if e.code in (429, 503) and attempt < 5:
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


def qa_gate(html, spec):
    """Mechanical + identity + content QA."""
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
    ids = set(re.findall(r'id=["\']([^"\']+)["\']', html))
    refs = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", html))
    missing = sorted(refs - ids)
    if missing:
        problems.append(f"JS references missing element ids: {missing}")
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

        mark("researcher", "working", "מפרט")
        spec = json_stage(
            "You are the researcher. Output ONLY a JSON object: "
            '{"name": str, "goal": str, "core_feature": str, '
            '"screens": [str], "features": [str], "data": str, '
            '"language": "he"|"en"}. No code, no prose.',
            f"Request title: {TITLE}\nDestination: {describe(dest)}\n"
            f"Existing app: {existing_note}\n\n{BODY[:6000]}"
            + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else "")
            + (f"\n\nAttachment summary:\n{attach_summary[:4000]}"
               if attach_summary else ""),
            ["name", "goal", "core_feature", "features"], "spec")
        mark("researcher", "done", "מפרט מוכן")

        mark("designer", "working", "עיצוב")
        design = json_stage(
            "You are the designer. Output ONLY JSON: "
            '{"layout": str, "colors": [str], "typography": str, "notes": str}. '
            "Restrained colors, no gradients/glow, mobile-first.",
            f"Spec JSON:\n{json.dumps(spec, ensure_ascii=False)[:3000]}"
            + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else ""),
            ["layout", "colors"], "design", 600)
        mark("designer", "done", "כיוון עיצובי מוכן")

        mark("lead", "working", "בונה")
        html, problems = "", ["not built yet"]
        for attempt in range(3):  # initial + max 2 bounded repairs
            prompt = (
                "Build a complete single-file web app.\n\n"
                f"Canonical spec JSON:\n{json.dumps(spec, ensure_ascii=False)}\n\n"
                f"Design JSON:\n{json.dumps(design, ensure_ascii=False)}\n\n"
                + (f"Attachments:\n{attach_summary[:3000]}\n\n" if attach_summary else "")
                + f"Lessons:\n{lessons()}\n\n"
                "Rules: one self-contained HTML file, inline CSS/JS, mobile-first, "
                "real functionality not a mockup, Hebrew RTL if language=he. "
                "External data: keyless APIs only, never invent data or API "
                "endpoints; if an external call fails show sample/offline data "
                "and finish. Do not write probe scripts, do not self-QA more "
                "than twice. Output ONLY the HTML in a code block."
                + (f"\n\nEXTRA EMPHASIS FOR THIS RERUN (boss instruction, follow it): {EXTRA}" if EXTRA else ""))
            if existing_html:
                prompt += ("\n\nUPDATE/REPAIR pinned to the existing app in this "
                           "repo: same identity, smallest diff that satisfies "
                           "the request, never replace it with an unrelated "
                           f"app. Current index.html:\n{existing_html[:9000]}")
            if problems and attempt:
                prompt += (f"\n\nFix these QA problems: {problems}\n"
                           f"Previous HTML:\n{html[:9000]}")
            html = continue_html(extract_html(call_model(
                "You are the lead builder. You write the whole core yourself.",
                prompt, 6000)))
            mark("tester", "working", f"בדיקה {attempt + 1}")
            problems = qa_gate(html, spec)
            if not problems:
                break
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
        mark("tester", "done", "בדיקות עברו")

        mark("critic", "working", "מבקר")
        critic_skipped = False
        try:
            critique = call_model(
                "You are the advisory critic. 5 short bullets: matches spec? "
                "biggest weakness? You advise only, you do not veto. No code.",
                f"Spec JSON:\n{json.dumps(spec, ensure_ascii=False)[:2000]}\n\n"
                f"HTML head:\n{html[:4000]}", 400)
            mark("critic", "done", "ביקורת מוכנה")
        except Exception as e:
            critic_skipped = True
            critique = f"SKIPPED (critic unavailable: {e}). Not a pass."
            mark("critic", "failed", "דולג: " + str(e)[:60])
            record_error(f"manager-app/{slug}", "critic",
                         f"critic skipped: {e}"[:200], "model 503/unavailable",
                         "reported as skipped, never passed",
                         "critic-skipped flag; existing-repo upgrade held")

        out = ROOT / "build-output"
        out.mkdir(exist_ok=True)
        # Whitelist: builder output is app files only, never platform files.
        (out / "index.html").write_text(html)
        (out / "meta.json").write_text(json.dumps(
            {"slug": slug, "task": task, "destination": dest,
             "existing_app": bool(existing_html), "critic_skipped": critic_skipped,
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
