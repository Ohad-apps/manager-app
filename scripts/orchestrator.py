#!/usr/bin/env python3
"""Deterministic orchestrator layer for the manager factory.

Evidence (RESEARCH.md, 2026-12-29): centralized coordination beats a
swarm on sequential/tool-heavy coding (Kim et al. 180 configurations);
deterministic verifiers the agent cannot bypass (Spotify Honk); typed
plan + acceptance tests before building (least-to-most, TDD prompting);
token-bucket pacing under the 40 requests/minute ceiling (tokens are
unlimited, rate is the binding constraint); fixed benchmark set with
failure taxonomy by stage (SWE-bench style).

The orchestrator is deterministic code. The planner LLM fills a typed
plan slot; this module validates it. Invalid plan = visible stop.
Project types without a real pipeline are a visible stub: the plan is
recorded and Ohad is asked on the issue. They are NEVER silently
built as web.
"""
import re
import threading
import time

# --- Project types -------------------------------------------------------
# web: fully supported (two-pass builder + verifiers + judge + Pages).
# game-web: canvas game on the same web pipeline (game skill pack,
#   interaction + canvas pixel gates already in qa_gate/screenshot).
# android-apk / rust / godot: stub. No pipeline exists yet (skeleton
#   phase 2/3), so planning records the plan and stops visibly.
# unknown: planner could not classify -> ask Ohad, never guess.
PROJECT_TYPES = ("web", "game-web", "android-apk", "rust", "godot", "unknown")
SUPPORTED_TYPES = ("web", "game-web")
STUB_TYPES = ("android-apk", "rust", "godot")

GENRE_SKILLS = ("canvas-simulation", "game", "dashboard", "form-tool", None)

# Explicit "Type: X" line in the issue (manager UI writes one) is a
# hard constraint: the planner must agree with it or the plan is
# invalid. This is what stops an "android-apk" request from being
# silently planned (and built) as a website.
_TYPE_ALIASES = {
    "website": "web", "web": "web", "site": "web", "web-app": "web",
    "game-web": "game-web", "web-game": "game-web", "browser-game": "game-web",
    "android-apk": "android-apk", "android": "android-apk", "apk": "android-apk",
    "rust": "rust", "godot": "godot",
}


def explicit_type(title, body):
    """Deterministic type constraint from an explicit Type: line, else None."""
    m = re.search(r"(?im)^\s*Type:\s*([A-Za-z][A-Za-z0-9_-]*)\s*$", body or "")
    if not m:
        return None
    return _TYPE_ALIASES.get(m.group(1).strip().lower(), "unknown")


def pipeline_for(project_type, explicit=None):
    """Which pipeline runs a type, or None for stub/unknown.
    android-apk runs only when Ohad explicitly chose it in the issue."""
    if project_type in SUPPORTED_TYPES:
        return "web"
    if project_type == "android-apk" and explicit == "android-apk":
        return "android-apk"
    return None


# --- Typed plan schema ---------------------------------------------------
PLAN_FIELDS = ("project_type", "genre_skill", "acceptance_tests",
               "implementation_order", "risks", "estimated_requests",
               "rationale")


def validate_plan(plan, explicit=None):
    """Deterministic schema validation. Returns list of problems ([]=ok).

    No silent fixing: anything wrong is named exactly and the caller
    stops visibly (after at most one concrete-feedback repair call).
    """
    problems = []
    if not isinstance(plan, dict):
        return ["plan is not a JSON object"]
    for field in PLAN_FIELDS:
        if field not in plan:
            problems.append(f"plan missing field: {field}")
    if problems:
        return problems
    ptype = plan["project_type"]
    if ptype not in PROJECT_TYPES:
        problems.append(
            f"project_type {ptype!r} not in {list(PROJECT_TYPES)}")
    if explicit and ptype != explicit:
        problems.append(
            f"project_type {ptype!r} contradicts explicit issue "
            f"Type {explicit!r}; refusing to silently reclassify")
    if plan["genre_skill"] not in GENRE_SKILLS:
        problems.append(
            f"genre_skill {plan['genre_skill']!r} not in "
            f"{[g for g in GENRE_SKILLS if g]} or null")
    tests = plan["acceptance_tests"]
    if not isinstance(tests, list) or not (4 <= len(tests) <= 7) or \
            not all(isinstance(t, str) and len(t.strip()) >= 8 for t in tests):
        problems.append(
            "acceptance_tests must be 4-7 concrete observable strings")
    order = plan["implementation_order"]
    if not isinstance(order, list) or not (2 <= len(order) <= 12) or \
            not all(isinstance(s, str) and s.strip() for s in order):
        problems.append("implementation_order must be 2-12 ordered steps")
    risks = plan["risks"]
    if not isinstance(risks, list) or len(risks) > 8 or \
            not all(isinstance(r, str) and r.strip() for r in risks):
        problems.append("risks must be a list of at most 8 strings")
    est = plan["estimated_requests"]
    if not isinstance(est, int) or isinstance(est, bool) or \
            not (1 <= est <= 200):
        problems.append("estimated_requests must be an integer 1-200")
    elif est < 10:
        # Clean path alone is ~6 calls; repairs/retries are normal.
        problems.append("estimated_requests below floor 10: clean path "
                        "is ~6 calls before any repair or retry")
    # Multi-file contract (owner 2026-12-29): web output is exactly
    # index.html + style.css + app.js. Plans may name those three;
    # other file stacks (bundlers, frameworks) are still rejected.
    for step in plan.get("implementation_order", []):
        low = str(step).lower()
        for bad in ("webpack", "vite", "npm ", "node_modules",
                    "react", "vue", "angular", "typescript", ".tsx"):
            if bad in low:
                problems.append(
                    f"plan assumes unsupported stack ({bad}); web "
                    "contract is index.html + style.css + app.js, "
                    "no bundler/framework")
    if not isinstance(plan["rationale"], str) or \
            len(plan["rationale"].strip()) < 10:
        problems.append("rationale must be a short explanation string")
    return problems


def plan_comment(plan, requests_so_far=0, rate_limit_rpm=40):
    """Plan summary posted to the issue at build start."""
    tests = "\n".join(f"- {t}" for t in plan["acceptance_tests"])
    order = "\n".join(f"{i + 1}. {s}"
                      for i, s in enumerate(plan["implementation_order"]))
    risks = "\n".join(f"- {r}" for r in plan["risks"]) or "- (none named)"
    return (
        "תוכנית האורקסטרטור (לפני בנייה):\n\n"
        f"- סוג פרויקט: **{plan['project_type']}**"
        f" (צינור: {pipeline_for(plan['project_type'], plan['project_type']) or 'אין עדיין'})\n"
        f"- סקיל ז'אנר: {plan['genre_skill'] or 'ללא'}\n"
        f"- הערכת בקשות מודל: ~{plan['estimated_requests']}"
        f" (מגבלה: {rate_limit_rpm} בקשות/דקה, טוקנים ללא הגבלה)\n"
        f"- נימוק: {plan['rationale']}\n\n"
        f"מבחני קבלה:\n{tests}\n\n"
        f"סדר מימוש:\n{order}\n\n"
        f"סיכונים:\n{risks}\n\n"
        "החוקר והמעצב עובדים במקביל תחת מגבלת הקצב, בונה ראשי אחד "
        "כותב בשני מעברים, שופט ויזואלי שדולג עוצר פרסום.")


def stub_comment(plan):
    """Question/stop comment for stub or unknown project types."""
    ptype = plan["project_type"]
    if ptype == "unknown":
        head = ("עצרתי לפני בנייה: לא הצלחתי לסווג את סוג הפרויקט "
                "בביטחון, ואני לא מנחש בשקט.")
        ask = ("אוהד, איזה סוג זה? web / game-web נתמכים עכשיו; "
               "android-apk נתמך רק בבחירה מפורשת Type: android-apk; "
               "rust / godot עדיין לא. ערוך את שורת "
               "ה־Type בבקשה או שלח בקשה חדשה עם הסוג המדויק.")
    else:
        head = (f"עצרתי לפני בנייה: סוג הפרויקט **{ptype}** מתוכנן "
                "אבל הצינור שלו עדיין לא בנוי (stub גלוי).")
        ask = ("אוהד, לא בניתי את זה כאתר במקום זה. האפשרויות: "
               + ("(1) לאשר APK במפורש: שלח בקשה עם Type: android-apk, "
                  if ptype == "android-apk" else
                  "(1) לבנות עכשיו את צינור ה־" + ptype + " כפרויקט "
                  "פלטפורמה, ")
               + "(2) לשנות את הבקשה ל־web/game-web, "
               "(3) להשאיר בהמתנה. התוכנית נשמרה ב־plans/ בריפו.")
    tests = "\n".join(f"- {t}" for t in plan["acceptance_tests"])
    return (f"{head}\n\n{ask}\n\n"
            f"התוכנית שנרשמה: סוג {ptype}, סקיל "
            f"{plan['genre_skill'] or 'ללא'}, הערכת בקשות "
            f"~{plan['estimated_requests']}.\n"
            f"נימוק: {plan['rationale']}\n\nמבחני קבלה מתוכננים:\n{tests}")


# --- Rate limiter: token bucket, 40 requests/minute ----------------------
class TokenBucket:
    """Thread-safe token bucket pacing for NVIDIA calls.

    Capacity is the allowed burst, refill is the sustained rate
    (standard token-bucket split; see RESEARCH.md). Defaults admit the
    researcher+designer parallel pair instantly (capacity 2) and then
    refill at 38/minute, so no 60-second window can contain more than
    2 + 38 = 40 admissions. Every model call, retry and parallel
    helper takes a token from this one shared bucket.

    acquire() blocks (queues visibly via the returned wait) instead of
    bursting into a 429. Clock and sleep are injectable for dry tests.
    """

    def __init__(self, capacity=2, refill_per_minute=38.0,
                 clock=time.monotonic, sleep=time.sleep):
        if capacity < 1 or refill_per_minute <= 0:
            raise ValueError("bucket needs capacity>=1 and refill>0")
        self.capacity = float(capacity)
        self.refill_per_sec = refill_per_minute / 60.0
        self.limit_rpm = int(capacity + refill_per_minute)
        self._tokens = float(capacity)
        self._last = clock()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self.admitted = 0
        self.total_wait_s = 0.0

    def _refill(self, now):
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.capacity,
                           self._tokens + elapsed * self.refill_per_sec)
        self._last = max(self._last, now)

    def try_acquire(self, now=None):
        """Non-blocking: (admitted, wait_seconds_until_token)."""
        with self._lock:
            now = self._clock() if now is None else now
            self._refill(now)
            # Epsilon: exact-deficit sleeps can land at 0.9999999999
            # tokens and livelock on float precision (found by the
            # fake-clock dry test, 2026-12-29).
            if self._tokens >= 1.0 - 1e-9:
                self._tokens = max(0.0, self._tokens - 1.0)
                self.admitted += 1
                return True, 0.0
            return False, (1.0 - self._tokens) / self.refill_per_sec

    def acquire(self, label=""):
        """Block until admitted. Returns seconds waited (0 if instant)."""
        waited = 0.0
        while True:
            ok, wait = self.try_acquire()
            if ok:
                if waited:
                    with self._lock:
                        self.total_wait_s += waited
                return waited
            # Sleep outside the lock so parallel helpers can still be
            # admitted/refilled; re-check after waking (another thread
            # may have taken the token first, then we wait again).
            self._sleep(min(wait, 5.0))
            waited += min(wait, 5.0)

    def snapshot(self):
        with self._lock:
            self._refill(self._clock())
            return {"limit_rpm": self.limit_rpm,
                    "bucket_capacity": self.capacity,
                    "refill_per_minute": round(self.refill_per_sec * 60, 1),
                    "tokens_available": round(self._tokens, 2),
                    "admitted": self.admitted,
                    "total_wait_s": round(self.total_wait_s, 1)}


def merge_errors(local, remote):
    """Merge two registry/errors.json payloads (concurrent appends).

    Remote entries win by id; local entries whose error text is not
    in remote are appended with fresh sequential ids. Used when a
    platform push lands mid-build and the bot's registry commit
    conflicts on rebase (city run 52521467074, 2026-12-29: status
    went stale and lied because push failure was only printed).
    """
    merged = list(remote.get("errors", []))
    known = {e.get("error") for e in merged}
    for entry in local.get("errors", []):
        if entry.get("error") not in known:
            entry = dict(entry)
            entry["id"] = f"E-{len(merged) + 1:03d}"
            merged.append(entry)
            known.add(entry.get("error"))
    return {"errors": merged}
