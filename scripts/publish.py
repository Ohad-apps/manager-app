#!/usr/bin/env python3
"""Preflight + publish jobs: the ONLY place MANAGER_GITHUB_TOKEN exists.

No model calls here. Model-generated code is pushed as text, never executed.
Destination (from the issue's manager-destination block):
  new      -> create exactly Ohad-apps/<repo> (name Ohad picked) + Pages.
              Taken name = visible failure, never a silent suffix rename.
  existing -> agents work on Ohad-apps/<repo> at its root; update/repair
              in place if index.html already exists; enable Pages if needed.
Preflight validates destination + token BEFORE any model quota is spent.
"""
import base64, json, os, subprocess, sys, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from destination import parse_destination, describe, site_url, resolve_effective
import github_app

ROOT = Path(__file__).resolve().parent.parent
TOKEN, TOKEN_SOURCE = github_app.resolve_publish_token(
    os.environ.get("MANAGER_GITHUB_TOKEN", ""))
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "Ohad-apps/manager-app")
ISSUE = os.environ.get("ISSUE_NUMBER", "")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")

SETUP_MSG = (
    "חסר סיקרט MANAGER_GITHUB_TOKEN, אז הצוות לא יכול ליצור ריפו חדש "
    "או לעבוד על ריפו קיים. הבנייה עצרה לפני שבוזבזה מכסת מודל, "
    "בלי fallback שקט.\n\n"
    "הקמה חד־פעמית:\n"
    "1. צור טוקן: https://github.com/settings/personal-access-tokens/new "
    "(fine-grained, resource owner: Ohad-apps, כל הריפואים כולל עתידיים, "
    "הרשאות Administration/Contents/Workflows/Pages: read-write, תפוגה קצרה)\n"
    "2. הוסף אותו כסיקרט בשם MANAGER_GITHUB_TOKEN כאן: "
    "https://github.com/Ohad-apps/manager-app/settings/secrets/actions\n"
    "3. שלח בקשה חדשה מהמנהל.")


def api(method, path, body=None, token=None):
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {token or TOKEN}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def comment(body):
    if GH_TOKEN and ISSUE:
        api("POST", f"/repos/{REPO}/issues/{ISSUE}/comments",
            {"body": body}, token=GH_TOKEN)
    print(body[:400])


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def record_failure(project, error):
    """Error registry + status, committed. Visible, counted, never silent."""
    try:
        path = ROOT / "registry" / "errors.json"
        data = json.loads(path.read_text())
        for e in data["errors"]:
            if e["error"] == error:
                e["count"] += 1
                break
        else:
            data["errors"].append({
                "id": f"E-{len(data['errors']) + 1:03d}", "project": project,
                "category": "publish", "error": error,
                "cause": "see issue log", "fix": "visible stop, no silent rename/fallback",
                "check": "preflight destination check before model quota",
                "count": 1,
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        git("add", "registry/errors.json")
        git("-c", "user.name=github-actions[bot]",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", f"record publish failure {project} [skip ci]")
        push_rebase()
    except Exception as inner:
        print("failure recording also failed:", inner)


def push_rebase():
    """Concurrent-push safety: fetch/rebase onto latest main, bounded."""
    for _ in range(3):
        if git("push").returncode == 0:
            return True
        git("fetch", "--unshallow", "origin", "main") if git("rev-parse", "--is-shallow-repository").stdout.strip()=="true" else git("fetch", "origin", "main")
        git("rebase", "origin/main")
    print("push failed after rebase retries")
    return False


def dispatch_pages():
    """GITHUB_TOKEN pushes don't trigger workflows: dispatch Pages explicitly.
    PAT pushes do trigger, so bot commits carry [skip ci] as loop guard."""
    status, data = api("POST",
        f"/repos/{REPO}/actions/workflows/pages.yml/dispatches",
        {"ref": "main"}, token=GH_TOKEN or TOKEN)
    print("pages dispatch:", status)
    return status in (201, 204)


def repo_exists(name):
    status, data = api("GET", f"/repos/Ohad-apps/{name}")
    return status, data


def preflight():
    if not TOKEN:
        comment(SETUP_MSG)
        print("FAILED: no publish credentials (GitHub App or PAT)")
        return 1
    print(f"publish credentials present via {TOKEN_SOURCE} "
          "(value never printed)")
    try:
        dest = resolve_effective(parse_destination(BODY, TITLE))
    except ValueError as e:
        comment(f"היעד בבקשה לא תקין, הבנייה עצרה לפני בזבוז מכסה: `{e}`\n"
                "שלח בקשה חדשה מהמנהל עם ריפו חדש בשם תקין או ריפו קיים.")
        print("FAILED destination:", e)
        return 1
    status, _ = repo_exists(dest["repo"])
    if status not in (200, 404):
        comment(f"בדיקת היעד נכשלה (GitHub HTTP {status}), כנראה טוקן "
                "לא תקין או חסרות הרשאות. הבנייה עצרה לפני בזבוז מכסה.")
        print("FAILED: destination check HTTP", status)
        return 1
    if dest["mode"] == "new" and dest["explicit"] and status == 200:
        comment(f"השם **{dest['repo']}** תפוס כבר (Ohad-apps/{dest['repo']} קיים). "
                "הבנייה עצרה לפני בזבוז מכסה ולא שיניתי שם בשקט.\n\n"
                "בחר שם אחר לריפו החדש, או שלח שוב עם ״ריפו קיים״ "
                "כדי שהצוות יעבוד על הריפו הזה.")
        print("FAILED: repo name taken:", dest["repo"])
        return 1
    if dest["mode"] == "existing" and status != 200:
        comment(f"הריפו הקיים שבחרת, Ohad-apps/{dest['repo']}, לא נמצא "
                f"(HTTP {status}). הבנייה עצרה לפני בזבוז מכסה.\n\n"
                "בדוק את השם, או שלח שוב עם ״ריפו חדש״.")
        print("FAILED: existing repo not found:", dest["repo"], status)
        return 1
    print("destination OK:", describe(dest))
    return 0


def put_file(repo, branch, path, content, message):
    status, existing = api("GET", f"/repos/Ohad-apps/{repo}/contents/{path}?ref={branch}")
    body = {"message": message, "branch": branch,
            "content": base64.b64encode(content.encode()).decode()}
    if status == 200 and isinstance(existing, dict) and existing.get("sha"):
        body["sha"] = existing["sha"]
    status, data = api("PUT", f"/repos/Ohad-apps/{repo}/contents/{path}", body)
    if status not in (200, 201):
        raise RuntimeError(f"push {path} to {repo} HTTP {status}: {str(data)[:200]}")
    return status


def ensure_pages(repo, branch):
    status, _ = api("GET", f"/repos/Ohad-apps/{repo}/pages")
    if status == 200:
        return "Pages already enabled"
    status, data = api("POST", f"/repos/Ohad-apps/{repo}/pages",
                       {"source": {"branch": branch, "path": "/"}})
    if status in (201, 409):
        return "Pages enabled"
    raise RuntimeError(f"Pages enable HTTP {status}: {str(data)[:200]}")


def update_gallery(dest, task, is_apk=False, unjudged=False):
    # Build job commits status.json during the build; refresh gallery +
    # status from latest main first or the push/rebase conflicts.
    git("fetch", "origin", "main")
    git("checkout", "origin/main", "--", "projects.json", "status.json")
    projects_path = ROOT / "projects.json"
    projects = json.loads(projects_path.read_text())
    site = site_url(dest)
    entry = next((p for p in projects["projects"]
                  if p.get("repo") == dest["repo"]), None)
    desc = task + (" (פורסם בלי שיפוט ויזואלי: שופט NVIDIA החזיר "
                   "503/דולג, לפי מדיניות הבעלים)" if unjudged else "")
    if entry is None:
        entry = {"name": dest["repo"], "he": task[:40], "desc": desc,
                 "type": "apk" if is_apk else "site", "repo": dest["repo"],
                 "site": site}
        projects["projects"].insert(1, entry)
    else:
        entry["site"] = site
        entry["desc"] = desc
    if unjudged:
        entry["visual_judge"] = "skipped-503-unjudged"
    else:
        entry.pop("visual_judge", None)
    projects_path.write_text(json.dumps(projects, ensure_ascii=False, indent=1))
    # Status marking: unjudged publish is visible in the office too.
    try:
        status_path = ROOT / "status.json"
        status = json.loads(status_path.read_text())
        status["visual_judge"] = ("skipped-503-unjudged" if unjudged
                                  else "ran")
        if unjudged:
            status.setdefault("agents", {}).setdefault("critic", {}).update(
                {"state": "failed",
                 "note": "שופט דולג (503) — פורסם בלי שיפוט, מסומן"})
        status_path.write_text(json.dumps(status, ensure_ascii=False, indent=1))
    except Exception as e:
        print("status marking failed:", e)
    git("add", "projects.json", "status.json")
    git("-c", "user.name=github-actions[bot]",
        "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "-m", f"gallery: {dest['repo']} from issue #{ISSUE} [skip ci]")
    push_rebase()
    dispatch_pages()


def main():
    if "--preflight" in sys.argv:
        return preflight()

    # Platform protection: publish only whitelisted app files.
    allowed = {"index.html", "style.css", "app.js", "meta.json",
               "screenshots", "app-files"}  # screenshots: artifact only
    present = {f.name for f in (ROOT / "build-output").iterdir()}
    if not present <= allowed:
        raise RuntimeError(f"build-output contains non-whitelisted files: "
                           f"{sorted(present - allowed)}")
    meta = json.loads((ROOT / "build-output" / "meta.json").read_text())
    dest0 = meta.get("destination") or {}
    gallery = {p.get("repo", "").split("/")[-1] for p in
               json.loads((ROOT / "projects.json").read_text())["projects"]}
    # Owner policy 2026-12-29 (evening, supersedes the hold): visual
    # judge skipped (NVIDIA 503/unavailable) = publish anyway, marked
    # unjudged in gallery, status and issue comment. Skipped is never
    # reported as passed; mechanical gates still must pass.
    unjudged = bool(meta.get("critic_skipped"))
    if unjudged:
        print("visual judge SKIPPED: publishing marked unjudged "
              "per owner policy")
    is_apk = meta.get("project_type") == "android-apk"
    app_files = {}
    if is_apk:
        base = ROOT / "build-output" / "app-files"
        for f in sorted(base.rglob("*")):
            if f.is_file():
                app_files[str(f.relative_to(base))] = f.read_text()
        if not meta.get("explicit_apk"):
            raise RuntimeError("APK publish refused: not explicitly "
                               "chosen (Type: android-apk missing)")
    else:
        for fname in ("index.html", "style.css", "app.js"):
            fp = ROOT / "build-output" / fname
            if fp.exists():
                app_files[fname] = fp.read_text()
        if "index.html" not in app_files:
            raise RuntimeError("build-output missing index.html")
    html = app_files.get("index.html", "")
    task = meta["task"]
    dest = resolve_effective(meta.get("destination") or parse_destination(BODY, TITLE))
    name = dest["repo"]
    plan = meta.get("plan") or {}
    spec_md = (f"# {task}\n\n## Orchestrator plan\n"
               f"{json.dumps(plan, ensure_ascii=False, indent=1)}\n\n"
               f"## Spec\n{meta['spec']}\n\n## Design\n"
               f"{meta['design']}\n\n## Critique\n{meta['critique']}\n")
    msg = f"generated app from manager issue #{ISSUE}"

    if dest["mode"] == "new":
        # Legacy auto-named issues may suffix; an explicit name Ohad picked
        # is created exactly or fails visibly. Never a silent rename.
        attempts = [name] if dest.get("explicit") else \
            [name] + [f"{name}-{i}" for i in range(2, 8)]
        created = None
        for candidate in attempts:
            status, data = api("POST", "/orgs/Ohad-apps/repos", {
                "name": candidate, "private": False, "auto_init": True,
                "description": task[:120], "has_issues": True})
            if status == 201:
                created = candidate
                break
            if status == 422 and "already exists" in json.dumps(data):
                if dest.get("explicit"):
                    raise RuntimeError(
                        f"repo name taken: Ohad-apps/{name} already exists. "
                        "Pick another name, or resend with existing-repo "
                        "destination to work on it. No silent rename.")
                continue
            raise RuntimeError(f"repo creation HTTP {status}: {str(data)[:300]}")
        if not created:
            raise RuntimeError("repo name collision unresolved")
        name = created
        dest = {**dest, "repo": name}
        branch = "main"
        for fname, content in app_files.items():
            put_file(name, branch, fname, content, msg)
        put_file(name, branch, "SPEC.md", spec_md, msg)
        live_line = (f"APK: GitHub Actions builds it; download from "
                     f"Releases: https://github.com/Ohad-apps/{name}/releases\n"
                     if is_apk else f"Live: {site_url(dest)}\n")
        put_file(name, branch, "README.md",
                 f"# {task}\n\nGenerated by Ohad's manager-app factory.\n"
                 + live_line + "MIT license.\n", msg)
        put_file(name, branch, "LICENSE",
                 "MIT License\n\nCopyright (c) 2026 Ohad\n", msg)
        action_he = "ריפו חדש נוצר"
    else:
        status, data = repo_exists(name)
        if status != 200:
            raise RuntimeError(f"existing repo Ohad-apps/{name} not found "
                               f"(HTTP {status}) at publish time")
        branch = data.get("default_branch", "main")
        status, _ = api("GET", f"/repos/Ohad-apps/{name}/contents/index.html?ref={branch}")
        updating = status == 200
        # Work at repo root. Never overwrite the repo's README/LICENSE.
        for fname, content in app_files.items():
            put_file(name, branch, fname, content, msg)
        put_file(name, branch, "MANAGER_SPEC.md", spec_md, msg)
        action_he = ("האתר הקיים בריפו עודכן (עדכון/תיקון, לא כפילות)"
                     if updating else "אתר נוסף לריפו הקיים")

    if is_apk:
        # Target repo workflow compiles + releases the APK.
        status, _ = api("POST",
            f"/repos/Ohad-apps/{name}/actions/workflows/build-apk.yml/dispatches",
            {"ref": branch})
        pages_note = (f"APK build dispatched in target repo (HTTP {status}); "
                      f"download from Releases when green: "
                      f"https://github.com/Ohad-apps/{name}/releases")
    else:
        pages_note = ensure_pages(name, branch)
    update_gallery(dest, task, is_apk, unjudged)
    agent_lines = "\n".join(
        f"- {'✓' if r.get('ok') else '✗'} {a}: {r.get('note','')}"
        for a, r in (meta.get("agent_results") or {}).items())
    rate = meta.get("rate") or {}
    judge_line = ("שופט ויזואלי: דולג (לא עבר)" if meta.get("critic_skipped")
                  else f"שופט ויזואלי: {meta.get('judge_status', 'רץ')}")
    comment(f"הצוות סיים. {action_he}: **Ohad-apps/{name}**\n\n"
            f"סוג פרויקט בתוכנית: **{plan.get('project_type', '?')}**"
            f" (סקיל: {plan.get('genre_skill') or 'ללא'}, "
            f"הערכה ~{plan.get('estimated_requests', '?')} בקשות)\n"
            f"{judge_line}\n"
            f"סוכנים (בקשות מודל: {meta.get('requests','?')}, "
            f"שיא קצב {rate.get('peak_rpm', '?')}/דקה מתוך "
            f"{rate.get('limit_rpm', 40)}):\n{agent_lines}\n\n"
            + (f"- APK: https://github.com/Ohad-apps/{name}/releases\n"
               if is_apk else f"- אתר חי: {site_url(dest)}\n")
            + f"- ריפו: https://github.com/Ohad-apps/{name}\n"
            f"- {pages_note}\n"
            f"- ביקורת המבקר:\n{meta['critique']}\n\n"
            + ("פורסם בלי שיפוט ויזואלי לפי מדיניות הבעלים "
               "(שופט NVIDIA החזיר 503/דולג, לא עבר). "
               if meta.get("critic_skipped") else "")
            + "בדיקות מכניות עברו. לא נבדק על מכשיר אמיתי. "
            "האתר יכול לקחת דקה לעלות ב־Pages.")
    print("PUBLISHED", name, dest["mode"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        try:
            dest = parse_destination(BODY, TITLE)
            project = f"Ohad-apps/{dest['repo']}"
        except Exception:
            project = "manager-app"
        record_failure(project, str(e)[:200])
        meta_note = ""
        try:
            meta = json.loads(
                (ROOT / "build-output" / "meta.json").read_text())
            plan = meta.get("plan") or {}
            rate = meta.get("rate") or {}
            meta_note = (f"\nסוג פרויקט בתוכנית: "
                         f"{plan.get('project_type', '?')}, שופט ויזואלי: "
                         f"{meta.get('judge_status', '?')}, בקשות מודל: "
                         f"{meta.get('requests', '?')} (שיא קצב "
                         f"{rate.get('peak_rpm', '?')}/דקה מתוך "
                         f"{rate.get('limit_rpm', 40)}).")
        except Exception:
            pass
        comment(f"הפרסום נכשל בצורה גלויה: `{e}`{meta_note}\n"
                "השגיאה נרשמה במרשם. אין שינוי שם שקט ואין fallback.")
        print("FAILED:", e)
        sys.exit(1)
