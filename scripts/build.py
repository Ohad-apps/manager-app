#!/usr/bin/env python3
"""Manager-app pipeline: one lead builder, helpers around it.

Context rule: the builder sees spec + relevant lessons + target folder only,
never the whole repo. Failures are visible: status.json + error registry +
issue comment. No silent fallback: if the chosen model fails, we stop.
"""
import json, os, re, subprocess, sys, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from destination import parse_destination, describe
import attachments as att

ROOT = Path(__file__).resolve().parent.parent
MODEL = os.environ.get("MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
API_KEY = os.environ.get("NVIDIA_API_KEY", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "Ohad-apps/manager-app")
ISSUE = os.environ.get("ISSUE_NUMBER", "")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")
AGENTS = ["researcher", "designer", "lead", "tester", "critic"]


def slugify(text):
    text = re.sub(r"^\[manager\]\s*", "", text.strip().lower())
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text[:48] or "app")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit(paths, message):
    git("add", *paths)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("-c", "user.name=manager-bot", "-c", "user.email=manager-bot@users.noreply.github.com",
        "commit", "-m", message)
    r = git("push")
    if r.returncode != 0:
        print("push failed:", r.stderr[-500:])


def set_status(task, states):
    data = {"updated": now(), "issue": int(ISSUE) if ISSUE.isdigit() else None,
            "task": task,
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
    except Exception as e:  # visible in log, never silent
        print("comment failed:", e)


def call_model(system, user, max_tokens=800, images=None):
    if not API_KEY:
        raise RuntimeError("NVIDIA_API_KEY secret is missing")
    payload = {"model": MODEL, "temperature": 0.4, "max_tokens": max_tokens,
               "stream": False, "chat_template_kwargs": {"enable_thinking": False},
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": (
                                [{"type": "text", "text": user}] +
                                [{"type": "image_url",
                                  "image_url": {"url": u}} for u in images]
                                if images else user)}]}
    req = urllib.request.Request(
        "https://integrate.api.nvidia.com/v1/chat/completions",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {API_KEY}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"NVIDIA HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not content.strip():
        raise RuntimeError(f"model {MODEL} returned empty content")
    return content


def extract_html(text):
    m = re.search(r"```(?:html)?\s*(<!doctype html.*?)```", text, re.S | re.I)
    if m:
        return m.group(1).strip()
    i = text.lower().find("<!doctype html")
    return text[i:].strip() if i >= 0 else ""


def qa_gate(html, title):
    problems = []
    if len(html) < 800:
        problems.append(f"file too small ({len(html)} bytes)")
    if "<title>" not in html.lower():
        problems.append("missing <title>")
    for marker in ("lorem ipsum", "TODO", "placeholder text"):
        if marker.lower() in html.lower():
            problems.append(f"placeholder marker: {marker}")
    if "<script" not in html.lower() and "<button" not in html.lower():
        problems.append("no interactive element found")
    return problems


def fetch_existing_index(repo):
    """Public read of existing app (org repos are public). Build job has no
    publish token, by design. Returns (html_or_None, note)."""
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
    dest = parse_destination(BODY, TITLE)
    slug = dest["repo"]
    task = re.sub(r"^\[manager\]\s*", "", TITLE)[:80]
    states = {}
    try:
        states["researcher"] = ("working", "קורא קבצים מצורפים")
        set_status(task, states)
        attach_summary, attach_warnings = "", []
        images, pdf_texts, attach_warnings = att.collect(BODY)
        if images or pdf_texts:
            try:
                attach_summary = call_model(
                    "You are the vision intake of a software factory. You read "
                    "the boss's attachments so the builder does not have to guess.",
                    att.summary_prompt(TITLE, pdf_texts, len(images)),
                    1200, images=images or None)
                print("vision summary chars:", len(attach_summary))
            except Exception as e:
                attach_warnings.append(f"vision summary failed: {e}")
                print("vision summary FAILED:", e)
        if attach_warnings:
            for w in attach_warnings:
                record_error(f"manager-app/{slug}", "attachment", w[:200],
                             "download/parse/vision failure",
                             "continued with prompt only, warned on issue",
                             "attachment failures recorded + warned, never silent")
            comment("אזהרה: חלק מהקבצים המצורפים לא נקראו, ממשיכים עם "
                    "הבקשה עצמה. לא שקט:\n- " + "\n- ".join(attach_warnings))
        states["researcher"] = ("working", "מפרט")
        set_status(task, states)
        existing_html, existing_note = (None, "")
        if dest["mode"] == "existing":
            existing_html, existing_note = fetch_existing_index(dest["repo"])
            print("destination:", describe(dest), "|", existing_note)
        spec = call_model(
            "You are the researcher in a software factory. Write a short build spec: goal, screens, features, data. Hebrew or English matching the request. No code.",
            f"Request title: {TITLE}\nDestination: {describe(dest)}\n"
            f"Existing app: {existing_note}\n\n{BODY[:6000]}"
            + (f"\n\nAttachment summary (vision intake):\n{attach_summary[:4000]}"
               if attach_summary else ""), 700)
        states["researcher"] = ("done", "מפרט מוכן")

        states["designer"] = ("working", "עיצוב")
        set_status(task, states)
        design = call_model(
            "You are the designer. Give concrete visual direction: layout, colors (restrained, no gradients/glow), typography, mobile-first. Short.",
            f"Spec:\n{spec[:3000]}", 500)
        states["designer"] = ("done", "כיוון עיצובי מוכן")

        states["lead"] = ("working", "בונה")
        set_status(task, states)
        html = ""
        problems = ["not built yet"]
        for attempt in range(3):  # initial + max 2 bounded repairs, anti-loop
            prompt = (
                f"Build a complete single-file web app.\n\nSpec:\n{spec[:3500]}\n\n"
                f"Design:\n{design[:1500]}\n\n"
                + (f"Attachments (what the boss sent):\n{attach_summary[:3000]}\n\n"
                   if attach_summary else "")
                + f"Lessons (follow them):\n{lessons()}\n\n"
                "Rules: one self-contained HTML file, inline CSS/JS, no external assets, "
                "mobile-first, works offline, real functionality not a mockup, "
                "Hebrew RTL if the request is Hebrew. Output ONLY the HTML in a code block.")
            if existing_html:
                prompt += ("\n\nUPDATE/REPAIR of the existing app in this repo "
                           "(pinned: same app, same identity, improve it, do "
                           "not replace it with an unrelated app). Current "
                           f"index.html:\n{existing_html[:9000]}")
            if problems and attempt:
                prompt += f"\n\nFix these QA problems from the previous attempt: {problems}\nPrevious HTML:\n{html[:9000]}"
            html = extract_html(call_model(
                "You are the lead builder. You write the whole core yourself.", prompt, 6000))
            states["tester"] = ("working", f"בדיקה {attempt + 1}")
            set_status(task, states)
            problems = qa_gate(html, task)
            if not problems:
                break
            states["tester"] = ("failed", "; ".join(problems)[:80])
            states["lead"] = ("working", f"תיקון {attempt + 1}")
            set_status(task, states)
        if problems:
            raise RuntimeError("QA gate failed after repairs: " + "; ".join(problems))
        states["lead"] = ("done", "בנוי")
        states["tester"] = ("done", "בדיקות עברו")

        states["critic"] = ("working", "מבקר")
        set_status(task, states)
        critique = call_model(
            "You are the critic. In 5 short bullets: does this match the spec? biggest weakness? Do not rewrite code.",
            f"Spec:\n{spec[:2000]}\n\nHTML head:\n{html[:4000]}", 400)
        states["critic"] = ("done", "ביקורת מוכנה")

        out = ROOT / "build-output"
        out.mkdir(exist_ok=True)
        (out / "index.html").write_text(html)
        (out / "meta.json").write_text(json.dumps(
            {"slug": slug, "task": task, "destination": dest,
             "existing_app": bool(existing_html),
             "spec": spec, "design": design,
             "critique": critique}, ensure_ascii=False))
        set_status(task, states)
        commit(["status.json", "registry/errors.json"],
               f"build done {slug} from issue #{ISSUE}, awaiting publish")
        print("BUILD OK", slug)
        return 0
    except Exception as e:
        for a in AGENTS:
            if states.get(a, ("idle", ""))[0] == "working":
                states[a] = ("failed", str(e)[:80])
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
