"use strict";
/* Pure logic for the planning chat. No keys, no DOM, no network here,
   so scripts/test_manager_chat.js can dry-test all of it in Node. */
(function (root) {
  const ULTRA = "nvidia/nemotron-3-ultra-550b-a55b";
  const SUPER = "nvidia/nemotron-3.5-super-vl-120b-a12b";
  const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
  const TYPES = ["web", "game-web", "android-apk"];

  function validRepoName(n) {
    return !!n && REPO_RE.test(n) && !n.includes("..") && !/\.git$/i.test(n);
  }

  /* Issue draft in the exact format the pipeline expects:
     title "[manager] ...", a "Type: X" line (hard constraint for the
     planner; android-apk only when explicitly chosen), a human
     destination line, and the machine-readable destination block that
     scripts/destination.py parses. Destination is a new repo name or an
     existing repo root. Never a folder. */
  function buildIssueDraft(o) {
    const type = TYPES.includes(o.type) ? o.type : "web";
    const mode = o.destMode === "existing" ? "existing" : "new";
    const repo = String(o.repo || "").trim();
    if (!validRepoName(repo)) return { error: "שם ריפו לא תקין: אותיות אנגליות, מספרים, נקודה, מקף וקו תחתון בלבד." };
    const request = String(o.request || "").trim();
    if (!request) return { error: "אין בקשה לנסח. כתוב בצ׳אט מה לבנות קודם." };
    const titleText = String(o.title || request.split("\n")[0]).trim().slice(0, 80);
    const title = titleText.startsWith("[manager]") ? titleText : "[manager] " + titleText;
    const destHuman = mode === "new"
      ? "Destination: NEW repo Ohad-apps/" + repo + " (create exactly this name; if taken, stop visibly)"
      : "Destination: EXISTING repo Ohad-apps/" + repo + " (focus on this repo, work at its root; update/repair if it already has an app)";
    const parts = [
      "Type: " + type,
      destHuman,
      "<!-- manager-destination\n" + JSON.stringify({ mode: mode, repo: repo }) + "\n-->",
      "",
      "## Request",
      request,
    ];
    if (o.plan && String(o.plan).trim()) parts.push("", "## Plan (from planning chat)", String(o.plan).trim());
    parts.push("", "## Attachments",
      "Attach PDF/images/text files HERE in this GitHub issue (drag or paste into the text box). The team downloads and reads them (vision intake).");
    return { title: title, body: parts.join("\n"), type: type, mode: mode, repo: repo };
  }

  function prefilledIssueUrl(draft) {
    return "https://github.com/Ohad-apps/manager-app/issues/new?title=" +
      encodeURIComponent(draft.title) + "&body=" + encodeURIComponent(draft.body);
  }

  /* Visible model fallback, same policy as the factory agents:
     Ultra first (high thinking), on failure Super, and the switch is
     always reported to the user, never silent. */
  function modelPlan(failedModels) {
    const failed = new Set(failedModels || []);
    if (!failed.has(ULTRA)) return { model: ULTRA, fallback: false };
    if (!failed.has(SUPER)) return { model: SUPER, fallback: true };
    return null;
  }

  /* Chat self-limit, well under NVIDIA's 40 requests/minute. */
  function rateOk(timestamps, nowMs, limitPerMin) {
    const limit = limitPerMin || 20;
    const recent = (timestamps || []).filter(t => nowMs - t < 60000);
    return recent.length < limit;
  }

  /* Pick the workflow run that belongs to an issue: issue-triggered
     runs carry the issue title as display_title; fall back to the
     first run created at/after the issue. Returns null if none. */
  function pickRunForIssue(runs, issue) {
    if (!runs || !runs.length || !issue) return null;
    const byTitle = runs.find(r => r.event === "issues" && r.display_title === issue.title);
    if (byTitle) return byTitle;
    if (issue.created_at) {
      const t = Date.parse(issue.created_at);
      const after = runs.filter(r => Date.parse(r.created_at) >= t - 60000)
        .sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
      if (after.length) return after[0];
    }
    return null;
  }

  const AGENT_HE = { researcher: "חוקר", designer: "מעצב", lead: "בונה ראשי", tester: "בודק", critic: "מבקר" };
  const STATE_HE = { idle: "פנוי", working: "עובד", done: "סיים", failed: "נכשל" };

  /* Truthful one-paragraph live summary from real status.json + run.
     Anything unknown is said as unknown; nothing is invented. */
  function summarizeLive(status, run, issue, nowMs) {
    const lines = [];
    if (issue) lines.push("Issue #" + issue.number + ": " + issue.title +
      (issue.html_url ? " (" + issue.html_url + ")" : ""));
    if (run) {
      let elapsed = "";
      if (run.created_at) {
        const mins = Math.max(0, Math.round(((nowMs || Date.now()) - Date.parse(run.created_at)) / 60000));
        elapsed = ", התחיל לפני " + mins + " דק׳";
      }
      lines.push("ריצה #" + run.id + ": " + run.status +
        (run.conclusion ? " / " + run.conclusion : "") + elapsed +
        (run.html_url ? " (" + run.html_url + ")" : ""));
    } else if (issue) {
      lines.push("עדיין לא נמצאה ריצת Actions ל־issue הזה.");
    }
    if (status && status.agents) {
      const agents = Object.keys(AGENT_HE).map(id => {
        const s = status.agents[id] || { state: "idle", note: "" };
        return (AGENT_HE[id] || id) + ": " + (STATE_HE[s.state] || s.state) + (s.note ? " (" + s.note + ")" : "");
      });
      lines.push(agents.join(" · "));
      if (status.issue && issue && status.issue !== issue.number)
        lines.push("שים לב: status.json עדיין מדבר על issue #" + status.issue + ", לא על זה.");
      if (status.visual_judge) lines.push("שופט ויזואלי: " + status.visual_judge);
      if (status.model_fallback) lines.push("Fallback מודל: " + status.model_fallback);
      if (status.requests) lines.push("בקשות מודל: " + status.requests);
      if (status.updated) lines.push("סטטוס עודכן: " + status.updated + " UTC");
    } else {
      lines.push("אין status.json קריא כרגע.");
    }
    return lines.join("\n");
  }

  /* Last line of defence: never let a key-shaped string reach the UI,
     a log, or an issue body. */
  function stripSecrets(text) {
    return String(text || "")
      .replace(/nvapi-[A-Za-z0-9_-]+/g, "[key]")
      .replace(/github_pat_[A-Za-z0-9_]+/g, "[token]")
      .replace(/gh[pousr]_[A-Za-z0-9]+/g, "[token]");
  }

  const api = { ULTRA, SUPER, TYPES, validRepoName, buildIssueDraft, prefilledIssueUrl,
    modelPlan, rateOk, pickRunForIssue, summarizeLive, stripSecrets };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.ManagerChatCore = api;
})(typeof window !== "undefined" ? window : globalThis);
