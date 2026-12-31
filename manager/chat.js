"use strict";
/* Planning chat for the manager office.
   Security model: this page is static (GitHub Pages). No NVIDIA key and
   no GitHub token exist in code or repo. Both are BYOK: typed by Ohad,
   kept only in this browser's localStorage, sent only to NVIDIA /
   api.github.com, never logged, never put in an issue. Planning mode
   builds nothing; a build starts only when Ohad approves a drafted
   issue and it is opened as ohadiyy (the pipeline author gate). */
(function () {
  const C = window.ManagerChatCore;
  const $ = id => document.getElementById(id);
  const LS = {
    nvidia: "manager_chat_nvidia_key",
    github: "manager_chat_github_token",
    history: "manager_chat_history",
    last: "manager_chat_last_issue",
  };
  const esc = s => String(s).replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // Migrate the old BYOK field's key so Ohad does not paste it twice.
  if (!localStorage.getItem(LS.nvidia) && localStorage.getItem("byok_key"))
    localStorage.setItem(LS.nvidia, localStorage.getItem("byok_key"));

  let history = [];
  try { history = JSON.parse(localStorage.getItem(LS.history) || "[]"); } catch (e) { history = []; }
  let lastIssue = null;
  try { lastIssue = JSON.parse(localStorage.getItem(LS.last) || "null"); } catch (e) { lastIssue = null; }
  let lastRun = null, lastStatus = null, sendTimes = [], busy = false;

  function saveHistory() { localStorage.setItem(LS.history, JSON.stringify(history.slice(-40))); }
  function renderChat() {
    if (!$("chat-log")) return; // history still saved; chat.html renders it
    $("chat-log").innerHTML = history.map(m =>
      `<div class="chat-msg ${m.role === "user" ? "me" : "agent"}"><b>${m.role === "user" ? "אוהד" : "סוכן"}</b><div>${esc(m.content)}</div></div>`
    ).join("") || `<p class="note">מצב תכנון: ספר מה בא לך לבנות. אני אשאל שאלות קצרות, נבנה תוכנית, ורק כשתלחץ ״נסח issue״ ותאשר — משהו ירוץ.</p>`;
    $("chat-log").scrollTop = $("chat-log").scrollHeight;
  }
  function say(role, content) {
    history.push({ role: role, content: C.stripSecrets(content) });
    saveHistory(); renderChat();
  }

  // ---------- keys (BYOK, local only) ----------
  function refreshKeyState() {
    if (!$("chat-key-state")) return;
    $("chat-key-state").textContent =
      "NVIDIA: " + (localStorage.getItem(LS.nvidia) ? "שמור בדפדפן הזה ✓" : "לא הוזן") +
      " · GitHub: " + (localStorage.getItem(LS.github) ? "שמור בדפדפן הזה ✓" : "לא הוזן (אפשר לפתוח issue ידנית)");
  }
  if ($("chat-save-keys")) $("chat-save-keys").addEventListener("click", () => {
    const n = $("chat-nvidia-key").value.trim(), g = $("chat-github-token").value.trim();
    if (n) localStorage.setItem(LS.nvidia, n);
    if (g) localStorage.setItem(LS.github, g);
    $("chat-nvidia-key").value = ""; $("chat-github-token").value = "";
    refreshKeyState();
    say("assistant", "המפתחות נשמרו רק בדפדפן הזה. הם לא נשלחים לריפו, לא ל־issue ולא ללוג.");
  });
  if ($("chat-delete-keys")) $("chat-delete-keys").addEventListener("click", () => {
    localStorage.removeItem(LS.nvidia); localStorage.removeItem(LS.github);
    localStorage.removeItem("byok_key");
    refreshKeyState();
    say("assistant", "המפתחות נמחקו מהדפדפן הזה.");
  });
  refreshKeyState();

  // ---------- model call with visible fallback ----------
  async function callModel(messages) {
    const key = localStorage.getItem(LS.nvidia);
    if (!key) throw new Error("אין מפתח NVIDIA. הזן אותו למטה (BYOK, נשמר רק בדפדפן).");
    if (!C.rateOk(sendTimes, Date.now(), 20))
      throw new Error("יותר מדי בקשות בדקה. חכה רגע (הגבול של NVIDIA הוא 40/דקה, אני עוצר הרבה לפני).");
    const failed = [];
    for (;;) {
      const plan = C.modelPlan(failed);
      if (!plan) throw new Error("גם Ultra וגם Super נכשלו. נסה שוב עוד מעט.");
      sendTimes.push(Date.now());
      try {
        const r = await fetch("https://integrate.api.nvidia.com/v1/chat/completions", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Authorization": "Bearer " + key },
          body: JSON.stringify({
            model: plan.model, max_tokens: 4000, temperature: 0.4,
            chat_template_kwargs: { enable_thinking: true, reasoning_budget: 2000 },
            messages: messages,
          }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error("HTTP " + r.status);
        const text = d.choices && d.choices[0] && d.choices[0].message && d.choices[0].message.content;
        if (!text) throw new Error("תשובה ריקה מהמודל");
        return { text: text, model: plan.model, fallback: plan.fallback };
      } catch (e) {
        failed.push(plan.model);
        if (!C.modelPlan(failed)) throw e;
        say("assistant", "⚠️ " + plan.model + " נכשל (" + e.message + "). עובר גלויה ל־" + C.SUPER + ".");
      }
    }
  }

  const SYSTEM = [
    "You are the planning agent of Ohad's software factory (manager-app). Answer in Hebrew, short and concrete.",
    "You are in PLANNING MODE: nothing builds until Ohad presses the draft-issue button and approves. Never claim a build started.",
    "Help plan: product, design (clean, no AI slop, Hebrew RTL, iPhone 390x844 when relevant), acceptance tests, destination.",
    "Destination is either a NEW repo name Ohad picks or an EXISTING Ohad-apps repo worked on at its root. Never a folder.",
    "Type is web or game-web; android-apk ONLY if Ohad explicitly chose an APK.",
    "Ask at most 2-3 short clarifying questions at a time. When the plan is ripe, summarize it and tell him to press נסח issue.",
    "If asked what is happening now, answer ONLY from the live status block provided; if it is missing, say you do not know.",
  ].join("\n");

  async function sendChat(text) {
    if (busy) return;
    busy = true; if ($("chat-send")) $("chat-send").disabled = true;
    try {
      const live = lastIssue ? "\n\n[LIVE STATUS - real data]\n" + C.summarizeLive(lastStatus, lastRun, lastIssue) : "";
      const msgs = [{ role: "system", content: SYSTEM + live }]
        .concat(history.slice(-16).map(m => ({ role: m.role, content: m.content })));
      const res = await callModel(msgs);
      say("assistant", res.text + (res.fallback ? "\n(נענה ב־fallback: " + res.model + ")" : ""));
    } catch (e) {
      say("assistant", "שגיאה: " + C.stripSecrets(e.message) +
        " אם זו חסימת CORS מהדפדפן, התכנון עדיין אפשרי ידנית והבנייה דרך GitHub עובדת.");
    } finally { busy = false; if ($("chat-send")) $("chat-send").disabled = false; }
  }

  if ($("chat-send")) $("chat-send").addEventListener("click", () => {
    const text = $("chat-input").value.trim();
    if (!text) return;
    $("chat-input").value = "";
    say("user", text);
    sendChat(text);
  });
  if ($("chat-input")) $("chat-input").addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("chat-send").click(); }
  });
  if ($("chat-clear")) $("chat-clear").addEventListener("click", () => { history = []; saveHistory(); renderChat(); });

  // ---------- live status (real data only) ----------
  function ghHeaders() {
    const t = localStorage.getItem(LS.github);
    const h = { "Accept": "application/vnd.github+json" };
    if (t) h["Authorization"] = "Bearer " + t;
    return h;
  }
  async function refreshLive() {
    try {
      const r = await fetch("https://raw.githubusercontent.com/Ohad-apps/manager-app/main/status.json?t=" + Date.now());
      if (r.ok) lastStatus = await r.json();
    } catch (e) { /* keep previous */ }
    if (lastIssue) {
      try {
        const r = await fetch("https://api.github.com/repos/Ohad-apps/manager-app/actions/workflows/build.yml/runs?per_page=15",
          { headers: ghHeaders() });
        if (r.ok) {
          const d = await r.json();
          lastRun = C.pickRunForIssue(d.workflow_runs || [], lastIssue);
        }
      } catch (e) { /* public rate limit: status.json still shown */ }
    }
    if (!$("chat-live")) return;
    $("chat-live").textContent = lastIssue
      ? C.summarizeLive(lastStatus, lastRun, lastIssue)
      : "עוד לא נפתח issue מהצ׳אט הזה. כשתאשר טיוטה, הסטטוס החי יופיע כאן.";
    $("chat-stop").disabled = !(lastRun && lastRun.status !== "completed");
    $("chat-rerun").disabled = !(lastRun && lastRun.status === "completed");
  }
  if ($("chat-status-btn")) $("chat-status-btn").addEventListener("click", async () => {
    await refreshLive();
    say("assistant", lastIssue
      ? C.summarizeLive(lastStatus, lastRun, lastIssue)
      : "אין בנייה פעילה מהצ׳אט הזה, אז אין מה לדווח. אנחנו במצב תכנון.");
  });
  if ($("chat-live")) { refreshLive(); setInterval(refreshLive, 20000); }
  else refreshLive(); // chat page: keep lastStatus fresh for "מה קורה?"

  // ---------- stop / rerun (GitHub reality, honestly labelled) ----------
  if ($("chat-stop")) $("chat-stop").addEventListener("click", async () => {
    if (!lastRun) return;
    if (!localStorage.getItem(LS.github)) { say("assistant", "לעצירה צריך טוקן GitHub (Actions write). הזן אותו למטה, או עצור מהקישור לריצה."); return; }
    if (!confirm("לעצור את ריצה #" + lastRun.id + "?")) return;
    const r = await fetch("https://api.github.com/repos/Ohad-apps/manager-app/actions/runs/" + lastRun.id + "/cancel",
      { method: "POST", headers: ghHeaders() });
    say("assistant", r.status === 202 ? "בקשת עצירה נשלחה לריצה #" + lastRun.id + "." :
      "העצירה נכשלה: HTTP " + r.status + ". בדוק שלטוקן יש Actions write על manager-app.");
    setTimeout(refreshLive, 3000);
  });
  if ($("chat-rerun")) $("chat-rerun").addEventListener("click", async () => {
    if (!lastRun) return;
    if (!localStorage.getItem(LS.github)) { say("assistant", "להרצה מחדש צריך טוקן GitHub (Actions write)."); return; }
    if (!confirm("להריץ מחדש את ריצה #" + lastRun.id + " מההתחלה? (זה rerun, לא המשך מאמצע)")) return;
    const r = await fetch("https://api.github.com/repos/Ohad-apps/manager-app/actions/runs/" + lastRun.id + "/rerun",
      { method: "POST", headers: ghHeaders() });
    say("assistant", r.status === 201 ? "הריצה הופעלה מחדש מההתחלה." :
      "ההרצה מחדש נכשלה: HTTP " + r.status + ". אפשר גם לפתוח issue המשך עם הקשר.");
    setTimeout(refreshLive, 3000);
  });

  // ---------- draft issue ----------
  function currentDraft() {
    return C.buildIssueDraft({
      title: $("chat-draft-title").value,
      type: $("chat-draft-type").value,
      destMode: $("chat-draft-dest").value,
      repo: $("chat-draft-repo").value,
      request: $("chat-draft-request").value,
      plan: $("chat-draft-plan").value,
    });
  }
  function showDraft(draft) {
    $("chat-draft-box").hidden = false;
    $("chat-draft-preview").value = draft.title + "\n\n" + draft.body;
    $("chat-draft-box").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  if ($("chat-draft-btn")) $("chat-draft-btn").addEventListener("click", async () => {
    const userText = history.filter(m => m.role === "user").map(m => m.content).join("\n");
    if (!userText) { say("assistant", "כתוב קודם בצ׳אט מה לבנות, ואז אנסח issue."); return; }
    // Prefill fields from the conversation; the model (if key present)
    // writes the plan summary, otherwise a deterministic template.
    if (!$("chat-draft-request").value) $("chat-draft-request").value = userText;
    if (!$("chat-draft-title").value) $("chat-draft-title").value = userText.split("\n")[0].slice(0, 80);
    if (localStorage.getItem(LS.nvidia) && !$("chat-draft-plan").value) {
      say("assistant", "מנסח תוכנית מהשיחה…");
      try {
        const res = await callModel([
          { role: "system", content: "Summarize this planning chat into a build plan in Hebrew: product, design, acceptance tests (4-7, observable), destination suggestion (new repo name or existing repo), type (web/game-web; android-apk only if explicitly chosen). Short bullets. No invented facts." },
          { role: "user", content: history.map(m => m.role + ": " + m.content).join("\n") },
        ]);
        $("chat-draft-plan").value = C.stripSecrets(res.text);
      } catch (e) { say("assistant", "ניסוח התוכנית במודל נכשל (" + e.message + "). הטיוטה נבנית מהטקסט שלך, ערוך אותה ידנית."); }
    }
    const draft = currentDraft();
    if (draft.error) { say("assistant", draft.error + " מלא שם ריפו בטיוטה ולחץ שוב."); $("chat-draft-box").hidden = false; return; }
    showDraft(draft);
    say("assistant", "הטיוטה מוכנה למטה. ערוך מה שצריך, ורק אישור מפורש פותח issue ומפעיל בנייה.");
  });
  ["chat-draft-title", "chat-draft-type", "chat-draft-dest", "chat-draft-repo",
   "chat-draft-request", "chat-draft-plan"].forEach(id => {
    if (!$(id)) return;
    $(id).addEventListener("input", () => {
      const d = currentDraft();
      if (!d.error) $("chat-draft-preview").value = d.title + "\n\n" + d.body;
    }); });

  if ($("chat-approve")) $("chat-approve").addEventListener("click", async () => {
    const draft = currentDraft();
    if (draft.error) { say("assistant", draft.error); return; }
    if (!localStorage.getItem(LS.github)) {
      say("assistant", "אין טוקן GitHub, אז פותח לך issue מוכן ידנית. שלח אותו מהחשבון שלך וזה מפעיל.");
      window.open(C.prefilledIssueUrl(draft), "_blank");
      return;
    }
    if (!confirm("לפתוח issue כ־ohadiyy ולהפעיל בנייה?\n\n" + draft.title)) return;
    try {
      const r = await fetch("https://api.github.com/repos/Ohad-apps/manager-app/issues", {
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, ghHeaders()),
        body: JSON.stringify({ title: draft.title, body: C.stripSecrets(draft.body) }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error("HTTP " + r.status + " " + (d.message || ""));
      lastIssue = { number: d.number, title: d.title, html_url: d.html_url, created_at: d.created_at };
      localStorage.setItem(LS.last, JSON.stringify(lastIssue));
      say("assistant", "נפתח Issue #" + d.number + " והבנייה מתחילה: " + d.html_url +
        "\nשאל ״מה קורה עכשיו״ בכל רגע, או עצור מהכפתור למטה.");
      refreshLive();
    } catch (e) {
      say("assistant", "פתיחת ה־issue נכשלה: " + C.stripSecrets(e.message) +
        ". בדוק שלטוקן יש Issues write על manager-app בלבד. אפשר גם לפתוח ידנית מהכפתור השני.");
    }
  });
  if ($("chat-manual")) $("chat-manual").addEventListener("click", () => {
    const draft = currentDraft();
    if (draft.error) { say("assistant", draft.error); return; }
    window.open(C.prefilledIssueUrl(draft), "_blank");
  });
  if ($("chat-followup")) $("chat-followup").addEventListener("click", () => {
    if (!lastIssue) { say("assistant", "אין issue קודם מהצ׳אט הזה להמשיך ממנו."); return; }
    $("chat-draft-request").value = "המשך/תיקון ל־issue #" + lastIssue.number + " (" + lastIssue.html_url + ").\n" +
      C.summarizeLive(lastStatus, lastRun, lastIssue) + "\n\nמה לשנות: ";
    $("chat-draft-title").value = "המשך: " + lastIssue.title.replace("[manager] ", "");
    $("chat-draft-box").hidden = false;
    say("assistant", "טיוטת המשך מוכנה עם ההקשר. כתוב מה לשנות ואשר כרגיל.");
  });

  renderChat();
})();
