"use strict";
/* Dry tests for the planning chat core. Run: node scripts/test_manager_chat.js
   No network, no keys, no real issue is ever opened here. */
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const C = require(path.join(__dirname, "..", "manager", "chat-core.js"));

// Issue draft matches the pipeline format (destination.py + orchestrator.py)
let d = C.buildIssueDraft({ title: "משחק אוטובוס", type: "game-web", destMode: "new",
  repo: "bus2", request: "משחק בעברית", plan: "- בדיקה: הגה מסתובב" });
assert(d.title.startsWith("[manager] "));
assert(/^Type: game-web$/m.test(d.body));
const m = d.body.match(/<!--\s*manager-destination\s*(\{.*?\})\s*-->/s);
assert(m && JSON.parse(m[1]).mode === "new" && JSON.parse(m[1]).repo === "bus2");
assert(d.body.includes("## Request") && d.body.includes("## Plan (from planning chat)"));
assert(C.prefilledIssueUrl(d).startsWith("https://github.com/Ohad-apps/manager-app/issues/new?"));

// Existing repo root, never a folder; bad names and empty requests fail visibly
d = C.buildIssueDraft({ type: "web", destMode: "existing", repo: "evolution-lab", request: "תקן" });
assert(JSON.parse(d.body.match(/(\{.*?\})/s)[1]).mode === "existing");
assert(C.buildIssueDraft({ repo: "a/b", request: "x" }).error);
assert(C.buildIssueDraft({ repo: "ok", request: "  " }).error);
assert(C.buildIssueDraft({ repo: "..", request: "x" }).error);
// Unknown type falls back to web, never silently to android-apk
assert.strictEqual(C.buildIssueDraft({ type: "???", repo: "ok", request: "x" }).type, "web");
assert.strictEqual(C.buildIssueDraft({ type: "android-apk", repo: "ok", request: "x" }).type, "android-apk");

// Visible model fallback: Ultra -> Super -> stop
assert.strictEqual(C.modelPlan([]).model, C.ULTRA);
assert.strictEqual(C.modelPlan([C.ULTRA]).model, C.SUPER);
assert.strictEqual(C.modelPlan([C.ULTRA]).fallback, true);
assert.strictEqual(C.modelPlan([C.ULTRA, C.SUPER]), null);

// Rate self-limit under 40/min
const now = Date.now();
assert(C.rateOk([now, now], now, 20));
assert(!C.rateOk(Array(20).fill(now), now, 20));
assert(C.rateOk(Array(20).fill(now - 61000), now, 20));

// Run matching by issue title, then by time
const runs = [
  { id: 2, event: "issues", display_title: "[manager] אחר", created_at: "2026-12-30T18:00:00Z" },
  { id: 1, event: "issues", display_title: "[manager] שלי", created_at: "2026-12-30T17:00:00Z" },
];
assert.strictEqual(C.pickRunForIssue(runs, { title: "[manager] שלי" }).id, 1);
assert.strictEqual(C.pickRunForIssue(runs, { title: "x", created_at: "2026-12-30T17:59:00Z" }).id, 2);
assert.strictEqual(C.pickRunForIssue([], { title: "x" }), null);

// Live summary is truthful: real states, mismatch and judge are named
const s = C.summarizeLive(
  { issue: 8, updated: "2026-12-29 21:24", visual_judge: "skipped-503-unjudged", requests: 22,
    agents: { lead: { state: "done", note: "בנוי" }, critic: { state: "failed", note: "שופט דולג (503)" } } },
  { id: 99, status: "completed", conclusion: "success", created_at: "2026-12-30T18:00:00Z", html_url: "u" },
  { number: 9, title: "[manager] שלי", html_url: "i" }, Date.parse("2026-12-30T18:10:00Z"));
assert(s.includes("Issue #9") && s.includes("בונה ראשי: סיים") && s.includes("skipped-503-unjudged"));
assert(s.includes("status.json עדיין מדבר על issue #8"));
assert(C.summarizeLive(null, null, null).includes("אין status.json"));

// Secrets never survive into UI/issue text
assert(!C.stripSecrets("k nvapi-abc123 t github_pat_xyz ghp_abc").match(/nvapi-|github_pat_|ghp_/));

// No key-shaped strings anywhere in the shipped chat code
for (const f of ["manager/chat.js", "manager/chat-core.js", "manager/index.html"]) {
  const src = fs.readFileSync(path.join(__dirname, "..", f), "utf8");
  assert(!/nvapi-[A-Za-z0-9_-]{8,}/.test(src), f + " contains an NVIDIA key shape");
  assert(!/github_pat_[A-Za-z0-9_]{8,}/.test(src), f + " contains a GitHub token shape");
  assert(!/console\.log/.test(src) || f.endsWith("index.html"), f + " logs to console");
}
console.log("manager chat dry tests: all passed");
