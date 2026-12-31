# Manager App — Ohad's software factory

- **Gallery:** https://ohad-apps.github.io/manager-app/
- **Manager (iPhone-first):** https://ohad-apps.github.io/manager-app/manager/
- **Repo:** https://github.com/Ohad-apps/manager-app

## Current architecture (owner, 2026-12-31): builder + critic only

Planning happens in the chat with Ohad. The drafted `[manager]` issue
IS the plan/spec. Inside the repo run there are exactly two agents:

1. **Builder** — one OpenCode builder, Nemotron 3 Ultra, high
   thinking, isolated workspace, no GitHub token. It reads
   `context/issue.md` + spec/plan/skills and writes
   `index.html + style.css + app.js` (APK only on explicit
   `Type: android-apk`).
2. **Critic** — mechanical gates first (ids, functions, syntax,
   runtime, interaction, layout), then the vision critic screenshots
   the result and judges it against the issue plan. One focused
   repair if the critic fails it. Judge 503 = publish marked
   unjudged (owner policy), never called a pass.

No internal planner/researcher/designer/tester agents, no mockup, no
builder packet, and **no lessons injected into the builder**
(`registry/` is a historical record only). Routing is deterministic
from the issue `Type:` line; rust/godot/unknown stop visibly as a
stub, never silently built as web. Ultra falls back VISIBLY to
Nemotron 3.5 Super on model failure only. The sections below are
history; where they describe the old multi-agent pipeline, this
section supersedes them.

Ohad is the boss. He writes a request in the manager office, submits it as a
GitHub issue from his own account, and a team of NVIDIA-model agents builds it:
researcher (spec) and designer (static HTML/CSS mockup) in parallel, one lead
builder in two passes (HTML/CSS, then JS against it), tester (mechanical
+ visual QA), critic merged into the visual judge. Ohad picks the destination in the
manager: a **new repo** with a name he chooses, or an **existing repo** the
agents focus on and work on at its root. No folder option. The gallery
indexes everything.

## How a build runs

1. Manager UI: pick destination — new repo (type the name; live
   taken/free check) or existing repo (dropdown of org repos). It opens a
   prefilled `[manager]` issue with a machine-readable destination block.
   Ohad submits it himself. That is the security gate: the workflow only
   runs for issues authored by `ohadiyy` with a `[manager]` title. Nobody
   else can spend the quota.
2. **Preflight job** checks the publish token and the destination before
   any model quota is spent: explicit new name already taken, or existing
   repo not found = visible stop, no silent rename.
3. **Orchestrator plan** (deterministic, `scripts/orchestrator.py`): a
   planner with high thinking emits a typed plan JSON (project type,
   genre skill, 4–7 acceptance tests, implementation order, risks,
   estimated requests) before researcher/designer; schema validation
   is deterministic, invalid plan = visible stop. `web` is fully
   supported, `game-web` uses the web pipeline, `android-apk` /
   `rust` / `godot` are a visible stub (plan recorded in `plans/`,
   Ohad asked on the issue, never silently built as web), `unknown`
   asks Ohad. The plan summary is commented on the issue at start.
4. **Build job** calls NVIDIA (`NVIDIA_API_KEY` org secret; default model
   `nvidia/nemotron-3-ultra-550b-a55b` for ALL text agents
   (planner/researcher/designer/builder, owner 2026-12-30, probed live
   with thinking + reasoning_budget that day), HIGH thinking
   (`enable_thinking=true`, `reasoning_budget=8192`, capped at half a
   small call's output budget). On model failure an agent switches
   VISIBLY to `nvidia/nemotron-3.5-super-vl-120b-a12b` — log, registry,
   status.json and meta.json record it, sticky for the rest of the run,
   never silent. Vision (judge + attachment intake) stays on 3.5 Super
   VL; Ultra is text-only here. One lead writer; helpers around it. Bounded
   repair rounds (max 2). Per-agent status is republished to `status.json`
   at every step, truthfully: only the working agent shows working.
5. **Publish job** creates exactly the named new repo, or pushes into the
   chosen existing repo at its root (update/repair in place if `index.html`
   already exists; the repo's README/LICENSE are never overwritten),
   enables Pages if needed, updates the gallery index, and comments links.

Failures are visible: status, error registry entry, and an issue comment.
The only model fallback is the visible Ultra -> 3.5 Super switch
above; no silent fallback, and no silent repo rename. A skipped check is
reported as skipped, never as passed.

## Pipeline patterns (proven in Appcreator / AI City / chat3d)

- Canonical spec JSON between agents, validated at each handoff gate;
  no free-text telephone game.
- Identity QA (requested name/core feature present), pinned existing-repo
  upgrades with smallest diff, never replace the product.
- Truncated HTML continues from the cut point (bounded), never restarts.
- Streaming reasoning to the log counts as input/alive; 120s silence
  watchdog; no hard total time cap; max 2 repair rounds, max 2 self-QA,
  no probe scripts.
- Model life-probe before build; 429/503 visible backoff respecting
  Retry-After; 40 RPM pacing; model requests counted in status.
- Visual QA: Playwright screenshots (iPhone 390x844 + desktop 1280x800),
  vision judge compares result vs designer mockup, score <6 or critical
  defects return one prioritized focused fix to the builder (max 2 repairs,
  re-screenshot each round). Screenshots saved as workflow artifacts.
  Vision 503 after one retry = visual QA + critic SKIPPED, never passed;
  publish proceeds marked unjudged (owner policy 2026-12-29 evening).
  A bot comment template is not proof the critic ran.
- Locked element ids: the designer mockup gives every canvas/control/stat/
  panel a unique id; the pipeline extracts that canonical list and the
  builder's JS may use only those ids. A new element is allowed only when
  added to the HTML in the same output. Mechanical QA fails immediately
  naming the exact missing ids; duplicate ids fail too.
- Function gate: static QA before any screenshot fails bare calls to
  functions never defined in the file (including inline onclick handlers),
  naming the exact undefined functions. Builtins, method calls, declared
  variables and parameters pass. Builder/repair prompts: define every
  function you call, no invented names. Mechanical QA runs first;
  screenshot and visual judge only when it passes.
- Two-pass builder (owner decision 2026-12-29, replacing both the
  locked skeleton and full-file builds): pass 1 the builder writes
  HTML/CSS only (no JS/handlers), validated for locked mockup ids and
  layout-screenshotted; pass 2 it writes JS only against the locked
  pass-1 HTML + instruction packet + genre skill, and the pipeline
  assembles the file. Repairs are JS-only unless an HTML defect is
  proven (missing locked ids, layout/controls), then pass-1 repair +
  fresh JS. All gates stay: locked ids, function/syntax, runtime
  errors, Playwright interaction clicks, canvas pixel check, visual
  judge vs mockup, focused repair, judge-skipped holds publish.
- Genre skill library (`skills/`): instruction/example packs loaded
  selectively per request type (canvas-simulation, game, dashboard,
  form-tool, + hebrew-rtl for Hebrew) into designer/builder prompts
  Never the whole library.
- Visual judge skipped (NVIDIA 503) = publish anyway, marked unjudged
  in gallery (`visual_judge: skipped-503-unjudged`), status and issue
  comment (owner policy 2026-12-29 evening). Mechanical gates still
  must pass; skipped is never reported as passed.
- JS syntax gate (`node --check`), interaction test (Playwright clicks
  visible buttons + canvas, runtime errors after clicks fail QA), and a
  canvas pixel check (blank main canvas fails even if the judge is down).
  Judge screenshots are downscaled to 720px JPEG before the vision call.
- GITHUB_TOKEN pushes don't trigger workflows: Pages deploy is dispatched
  explicitly; PAT pushes do trigger, so bot commits carry `[skip ci]`.
  Status is read from raw `main`. Fetch/rebase retry on bot pushes.
- Builder output whitelisted to app files; platform files protected.
- Keyless APIs only, never invent data/endpoints; external API failure =
  sample/offline fallback and finish. Author gate: only `ohadiyy`.
- Per-agent ✓/✗ with reasons in status and the issue comment; only the
  actually-working agent shows working.

## One-time setup: MANAGER_GITHUB_TOKEN

Actions' built-in `GITHUB_TOKEN` cannot create organization repos, so repo
creation needs a PAT that Ohad creates and adds himself:

1. Create a fine-grained token: https://github.com/settings/personal-access-tokens/new
   - Resource owner: `Ohad-apps`
   - Repository access: all repositories (including future ones, so new app
     repos are covered)
   - Permissions: Administration, Contents, Workflows, Pages — read and write
   - Short expiry
2. Add it as a secret named `MANAGER_GITHUB_TOKEN`:
   https://github.com/Ohad-apps/manager-app/settings/secrets/actions

Security boundaries:

- The token exists **only** in the preflight/publish jobs. It is never in the
  build job's environment, so model calls never see it.
- Model-generated code is never executed in any job that holds the token; it
  is pushed as text.
- The BYOK key typed in the manager UI stays in that browser's localStorage
  only. It is never sent to this repo.
- Token scope is still broad (org-wide repo administration). Short expiry and
  deleting it when not building are the mitigations. This is Ohad's decision.

## Repo layout and the quality question

This repo holds only the platform: manager, gallery, registry, pipeline.
Generated apps do **not** pile up here; each lives in its own repo
(new, or the existing repo Ohad pointed the team at). Builder
context is scoped to spec + plan + packet + genre skills + target app
only, never the
whole repo, so a growing gallery does not degrade build quality. Complex or
large projects (CAD-scale, APK, Godot/Unity) also get their own repo; the
manager links to them and the gallery indexes both kinds.

- `index.html` + `projects.json` — gallery
- `manager/` — separate page files: `chat.html` (planning chat), `live.html`
  (live build), `projects.html`, `settings.html`; `index.html` redirects to
  chat. iOS-style tab bar links load a real page each time (owner 2026-12-31)
- `status.json` — live per-agent status, republished by the pipeline
- `registry/errors.json` — every fixed error, counted, with the check added
- `registry/lessons.md` — historical record only; NOT injected into any builder prompt (owner decision 2026-12-31)
- `scripts/destination.py` — destination block parsing/validation
- `scripts/attachments.py` — vision intake: download, PDF text, image downscale
- `scripts/build.py` — model job (no publish token)
- `scripts/publish.py` — publish job (only place the token exists)

## Limits (v1, honest)

- Generated output is a single-file web app. APK/Godot/Unity builds are
  roadmap, not v1.
- Attachments: no upload in the manager UI. PDF/images/text files are
  attached by Ohad in the GitHub issue step (a prefilled issue URL cannot
  carry files); the pipeline downloads them, extracts PDF
  text (pypdf, max 30 pages / 12k chars), downscales images, and the vision
  model summarizes them into the spec. Limits: max 8 files, 15MB each;
  scanned/image-only PDFs yield little text (reported, not hidden).
  Attachment failures are recorded in the registry and warned on the
  issue; the build continues with the prompt only.
- Direct NVIDIA chat from the manager UI may be blocked by CORS; the failure
  is shown, not faked. Building through GitHub does not depend on it.
- QA is mechanical/static (ids, undefined functions, placeholders,
  identity) plus screenshot + visual judge. No real-device testing of
  generated apps.
- NVIDIA free endpoint: 40 requests/minute, endpoints can be flaky or die.
  The pipeline stops visibly instead of silently switching models.

## Roadmap

- APK / Godot / Unity app repos from the same office
- PDF/image content parsing into the spec
- Mockup approval step before the lead builder writes code
- Per-model error statistics from the registry

MIT license.

- Rate pacing: tokens unlimited, **40 requests/minute** is the limit.
  One shared token bucket in the build job (burst 2 for the parallel
  researcher+designer pair, refill 38/min, never more than 40
  admissions in any 60s window); every call/retry/helper counts,
  queueing is logged, observed/peak rate shows in status and issue
  comments, 429/503 backoff honors Retry-After.
- Benchmarks: `benchmarks/benchmarks.json` fixes evolution (issue #1),
  city (issue #3) and a small dashboard (benchmark-dashboard) with
  acceptance criteria. Run via the **benchmark suite** workflow
  (workflow_dispatch) or `scripts/benchmark.py --run dashboard`;
  builds dispatch sequentially and results (pass/fail stage, model
  requests, judge status) land in `benchmarks/results.json`. A
  skipped visual judge publishes marked unjudged (owner policy) but is
  never a benchmark pass.

## External review 2026-12-29: adopted / rejected
Adopted: judge 503 JPEG ladder (720→480→320, logged sizes) + deterministic
layout checks (overlap/clipped text) before judge; planner single-file
validation + estimate floor 10; mandatory SCENE CONTRACT in designer packet
for canvas genres; complex Hebrew RTL benchmark case.
Rejected for now: restoring locked skeleton (Ohad cancelled it; two-pass +
scene contract is the compromise, A/B only with his approval); global rate
limiter (peak measured 4/min, per-job bucket suffices); GitHub App replacing
PAT and state-branch migration (real but large, staging/token work needs
owner setup); thinking A/B (needs controlled runs, not yet measured).

## Next stage 2026-12-29 (owner decisions)
- Visual judge: primary `nvidia/nemotron-3.5-super-vl-120b-a12b` (the only
  Nemotron 3.5 Super in NVIDIA /models, probed), JPEG ladder, then VISIBLE
  fallback to `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`. Fallback use
  is logged and recorded in verdict/meta; all models failing = skipped =
  publish held. Override with `JUDGE_MODELS` env (comma list).
- Multi-file web output: `index.html` + `style.css` + `app.js` contract,
  split deterministically from two-pass output, per-file gates, all three
  published. No bundler/framework.
- APK pipeline (`scripts/apk.py`): ONLY on explicit `Type: android-apk`.
  Planner-only classification stays a stub asking Ohad. Builder writes one
  programmatic-UI Kotlin MainActivity; deterministic Gradle template;
  compile gate in the build job; target repo workflow builds + releases
  the APK. Visual judge does not apply to APK (compile gate instead,
  marked explicitly).
- GitHub App publish auth (`scripts/github_app.py`, setup in
  `GITHUB_APP.md`): short-lived installation token when secrets exist,
  visible PAT fallback until Ohad installs the app.

## OpenCode lead builder 2026-12-29 (owner decision)
The lead builder is now OpenCode (`opencode-ai@1.19.6`, headless
`opencode run --auto --format json`) inside the build job only, replacing
the direct two-pass calls. Isolation: isolated workspace outside the repo
(`/tmp/manager-opencode-workspace`), scrubbed environment whitelist with
`NVIDIA_API_KEY` as the only secret (no GitHub token reaches OpenCode),
custom OpenAI-compatible NVIDIA provider
(`https://integrate.api.nvidia.com/v1`, key via `{env:NVIDIA_API_KEY}`),
permission rules allowing edits only to `index.html`/`style.css`/`app.js`
and bash only for `node --check app.js` (external_directory, webfetch and
subagents denied), plus a deterministic post-run allowlist validation.
Budgets: agent steps cap (28 initial / 16 repair), 600s silence watchdog,
30min per-attempt wall clock. Builder thinking is ON (owner 2026-12-29,
after the bus game shipped with overlapping panels): model options send
`chat_template_kwargs.enable_thinking=true` with a bounded
`reasoning_budget` of 8192 tokens per step, HIGH thinking
(owner 2026-12-30; output limit 24576, so
thinking cannot eat the whole step), `reasoning_content` interleaved;
reasoning events are logged (bounded preview) and count as alive for the
silence watchdog. Researcher/designer packets, mockup, skills
are seeded read-only under `context/`. Mechanical gates,
interaction screenshots, visual judge and the separate publish job are
unchanged; a skipped judge publishes marked unjudged (owner policy).

## Model switch 2026-12-30 (owner decision)
All text agents (planner, researcher, designer, OpenCode/APK builder)
run `nvidia/nemotron-3-ultra-550b-a55b` with HIGH thinking
(reasoning_budget 8192; planner/researcher output budget 20000,
designer 24000, builder output limit 24576/step). If Ultra fails
(HTTP/silence/empty after the existing bounded retries, or an OpenCode
run error), that agent switches visibly to
`nvidia/nemotron-3.5-super-vl-120b-a12b` for the rest of the run;
the switch is printed, registered (E-059 pattern), and recorded in
status/meta. QA failures are NOT model failures and do not trigger
the switch. Visual judge and attachment vision intake remain on
3.5 Super VL (judge 503 policy unchanged).

## Planning chat 2026-12-30 (owner decision)

The manager office opens with a chat agent in **planning mode** (default):
Ohad talks, the agent asks short clarifying questions and helps plan
product/design/acceptance tests/destination (new repo name or existing
repo root, never a folder; `android-apk` only if explicitly chosen).
Nothing builds in planning mode. **"נסח issue"** drafts a full issue in
the exact pipeline format (`[manager]` title, `Type:` line,
machine-readable destination block), shown editable; only a separate
explicit approval opens the issue as `ohadiyy` and starts a build.
Live panel polls the issue's Actions run + `status.json` every 20s;
"מה קורה עכשיו" answers from that real data only. Stop = cancel the
workflow run; "continue" = GitHub rerun from the start (labelled as
such, not a resume) or a follow-up issue carrying context.

Security: the site is static, so **no key exists in code or repo**.
Both keys are BYOK in Ohad's browser `localStorage` only, sent only to
NVIDIA / api.github.com, never logged or put in an issue, deletable in
one click. Chat model: Nemotron 3 Ultra, high thinking, visible
fallback to Nemotron 3.5 Super; chat self-limits to 20 requests/minute
(under NVIDIA's 40). The GitHub token Ohad creates is fine-grained,
resource owner `Ohad-apps`, **manager-app only**, Issues read-write +
Actions read-write, short expiry. Without it, planning/drafting still
work and the issue opens prefilled for manual submit. Pure logic lives
in `manager/chat-core.js`, dry-tested by `scripts/test_manager_chat.js`
(no network, no real issue). Not yet proven live: browser CORS to
NVIDIA and a real chat-opened issue (first real use will prove both).
