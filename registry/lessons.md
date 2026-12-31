# Lessons — historical record only

**Owner decision 2026-12-31: lessons are NOT injected into any builder
prompt or context** (not the OpenCode context, not the APK builder).
This file and `errors.json` are kept as a record for the platform and
for Ohad. The builder receives spec + plan + packet + genre skills,
and the deterministic gates enforce what matters. Do not re-add
injection without the owner's explicit approval.

## Identity check
- QA must verify the built thing is the ordered thing (title, core features), not only that a page loads. Warzone's map was replaced by a tasks app and QA passed it.

## Mockup concept check
- A named feature without its interaction concept is a failure. Show/approve the screen concept before a long build (Vibe Sketch terminal vs draw-area + bubble).

## Endpoint life-check
- Probe a model/endpoint with a tiny ping before a build depends on it. FLUX.1-dev died (HTTP 410). Failures stay visible; no silent fallback.

## RTL verification
- Hebrew text must be RTL and right-aligned, verified in the rendered form, not assumed from source settings.

## Skipped is not passed
- A critic/QA step that errored or was skipped is reported as skipped, never as passed.

## One lead writer
- One lead builder writes the core. Helpers research, design, test and critique in parallel. Parallel writing only for disjoint files on large projects.

## Repo destination
- Every app lives in its own repo: new repo with the name Ohad picks, or an existing repo he points the team at. No folders. Platform repo holds only manager/gallery/registry/pipeline.

## Bot commits do not trigger workflows
GITHUB_TOKEN pushes never trigger other workflows; PAT pushes do.
Bot commits carry [skip ci] as loop guard, Pages deploy is dispatched
explicitly, and status is read from raw main. Fetch/rebase before push.

## Canonical spec JSON, identity QA, pinned upgrades
Agents hand off a validated spec JSON, not free-text telephone.
QA checks the app contains the requested name/core feature.
Existing-repo upgrades pin identity, smallest diff, existing file
given to the builder, never replace the product.

## Critic skipped is not passed
Advisory critic never vetoes. A 503-skipped critic is reported as
skipped, never passed; publish proceeds marked unjudged.
A bot comment template is not proof the critic ran.

## Streaming, silence watchdog, no total cap
Reasoning streams to the log and counts as input (alive). 120s of
silence is dead; total time is not capped. Anti-loop: max 2 repairs,
max 2 self-QA, no probe scripts, external API failure = fallback+finish.

## Keyless APIs, never invent data
Only verified keyless APIs (FREE_APIS approach). Never invent data
or endpoints; sample/offline fallback is part of the deliverable.

## Empty content: thinking off, budget floor
Nemotron reasoning consumed a 5-token life-probe and returned empty
content (run 52367831876). Builder calls send enable_thinking=false,
max_tokens floor 256, empty content retries x3 with doubled budget,
then visible error. No silent model fallback.

## Commit identity must be github-actions[bot]
manager-bot@users.noreply.github.com maps to a real unrelated user
(Manager-Bot). Bot commits use 41898282+github-actions[bot]@users.noreply.github.com.

## Visual QA: render it, screenshot it, judge the pixels (qa-no-visual)
Mechanical QA (ids exist, no placeholders) passed an app that looked
horrible. Nobody had rendered it. After mechanical QA, Playwright
screenshots at iPhone 390x844 + desktop 1280x800 go to the vision model
with spec/design intent; score <6 or critical defects (overlap, clipped,
blank, unreadable) return concrete defects to the builder inside the
existing max-2 repairs. Vision 503 after one retry = SKIPPED in status
and meta, never claimed passed. Screenshots saved as workflow artifacts.

## Locked element ids from the designer mockup (qa-missing-ids)
evolution-lab 2026-12-29 (run 52463037169): builder JS referenced 15 ids
absent from its own HTML; two repairs never closed the gap, visual judge
never ran. Fix: designer mockup must give every canvas/button/slider/stat/
panel a unique id; pipeline extracts that canonical list and locks it.
Builder and repair prompts: JS uses only locked ids; a new element is
allowed only when added to the HTML in the same output. Mechanical QA
fails immediately naming the exact missing ids (getElementById and
querySelector('#x')), and duplicate ids fail too.

## Function gate: define every function you call (qa-undefined-functions)
evolution-lab 2026-12-29 (run 52485139532): ids locked, builder moved to
inventing function names — inspectorClose (inline onclick), then randomDNA
introduced by the repair itself. Runtime-error gate caught it only after
screenshot. Fix: static gate in qa_gate BEFORE screenshot. Bare calls
foo(...) must be defined in the same file (function/const/arrow/class/
assignment); builtins, method calls obj.foo(), declared variables,
parameters and inline-handler definitions pass; strings/comments are not
calls. Failure lists the exact undefined names. Builder and repair
prompts carry the same rule: no invented names, check every bare call
against your definitions before finishing. Mechanical QA now runs first;
screenshot/judge only when it passes.

## Skeleton-first: builder writes JS only (builder-whole-file-rewrite)
evolution-lab 2026-12-29: whole-file rewrites invented 15 element ids,
then undefined functions; each repair rewrote everything and introduced
new names. Fix: designer mockup is the locked HTML/CSS skeleton, lead
builder outputs ONLY JavaScript (+ optional CSS overrides), pipeline
injects it before </body>. Layout/ids cannot drift; repairs are JS-only
small diffs. Plus node --check syntax gate, Playwright interaction test
(click buttons/canvas, errors after clicks fail), canvas pixel check
(blank canvas fails without the judge), judge images downscaled 720px.

## Skeleton cancelled, unjudged publish held (owner, 2026-12-29)
living-city published with visual judge skipped (NVIDIA 503) because the
hold applied only to existing/gallery repos; result looked poor, canvas
scene had no designer. Owner cancelled skeleton-first entirely: mockup =
reference only, builder writes full HTML/CSS/JS. Kept: locked id contract,
function/syntax gates, runtime + Playwright interaction clicks, canvas
pixel check, visual judge vs mockup, one focused repair. Publish now held
when judge skipped for new repos too; one-time owner flag
allow_unjudged_publish overrides and is marked. Canvas drawing spec and
genre palette: no evidence in RESEARCH.md, not added.
- Two-pass builder: full-file builds invent ids/functions; pass 1 HTML/CSS validated + locked, pass 2 JS only, repairs JS-only unless HTML defect proven.

## Typed plan before building; stub types stop visibly (orchestrator)
Before 2026-12-29 the pipeline ignored the issue Type line entirely:
an android/rust/godot request would have been silently built as a
website. Fix: planner (high thinking) emits a typed plan JSON before
researcher/designer, deterministic schema validation in
scripts/orchestrator.py, one concrete-feedback repair then visible
stop. web/game-web supported; android-apk/rust/godot = visible stub
(plan recorded in plans/, Ohad asked on the issue); unknown asks.
Explicit Type line is a hard constraint on the planner.

## Rate is the budget: shared 40 RPM token bucket
Tokens unlimited, 40 requests/minute is the ceiling. Fixed 1.6s
spacing serialized admission of the parallel researcher+designer pair
and reported no rate. Fix: one shared token bucket (burst 2, refill
38/min, never >40 in any 60s window), all calls/retries/helpers take
tokens, queueing is logged, observed/peak rate in status + comments,
Retry-After backoff kept. Dry-test catch: exact-deficit bucket
sleeps land at 0.9999999999 tokens and livelock on float precision;
admit within 1e-9 of a full token.

## Benchmarks: fixed tasks, stage taxonomy, judge must run
Platform changes were judged by whichever build happened next. Fix:
benchmarks/benchmarks.json (evolution #1, city #3, dashboard),
sequential dispatch via scripts/benchmark.py / benchmark.yml, results
registry with pass/fail stage, requests, judge-skip. Skipped judge =
not a pass and blocks publish without Ohad's one-time flag.

## Creating a [manager] issue IS a dispatch
issues:opened starts the build. A runner that creates the benchmark
issue and then workflow_dispatches the same issue races two builds.
Fix: benchmark.py adopts the run triggered by issue creation and
only dispatches pre-existing issues.

## Platform push mid-build can stale the status (concurrent registry)
City run 52521467074 (2026-12-29): platform commits landed during the
build, the bot's registry/status commits conflicted on rebase, push
failure was only printed, and status.json froze at researcher/designer
working while the build actually failed at QA. Fix: commit() aborts a
conflicted rebase, resets to origin/main, merges registry entries
(orchestrator.merge_errors), re-applies status/plans, retries. Still:
avoid pushing platform changes during an active build when possible.

## Benchmark issues must be owner-authored (bot issue trap)
Benchmark workflow created dashboard issue #4 with GITHUB_TOKEN:
author github-actions[bot] fails the ohadiyy gate and GITHUB_TOKEN
issue creation does not trigger workflows, so the runner waited for a
run that never came and failed visibly. Fix: runner reuses only
ohadiyy-authored issues and, in Actions, refuses to create one —
owner creates it once (#5), runner dispatches it on reruns.

## Benchmark result commit needs git identity + HEAD:main
Benchmark rerun 52528498117 classified the dashboard correctly (fail,
publish stage, judge skipped) but its results commit never landed:
rebase ran without a git identity and push assumed a branch checkout
(detached HEAD). Fix: workflow sets bot identity, pushes HEAD:main.
Publish failure comment now also carries plan/judge/requests/rate so
the benchmark classifier can read the count.

- E-047: a gate that substring-scans free text will punish the model for naming what it avoided. Scan only the field that commits to action, skip negations.

## Judge 503 publishes marked unjudged (owner, 2026-12-29 evening)
Owner reversed the publish hold: if the visual judge is skipped
(NVIDIA 503/unavailable), publish anyway and mark it unjudged in
gallery, status and issue comment. Mechanical gates still must pass,
skipped is never reported as passed, and a benchmark with a skipped
judge is still not a pass.

## Builder thinking bounded (owner, 2026-12-29)
Bus game shipped overlapping/empty panels: text packet + no builder
thinking = layout improvised during code writing. Builder now thinks
with reasoning_budget 4096/step (output 16384); reasoning events count
as alive for the 600s silence watchdog. Unproven live until next build.

## Ultra primary, Super visible fallback (owner, 2026-12-30)
All text agents run Nemotron 3 Ultra high thinking; a model failure
switches that run visibly (sticky) to Nemotron 3.5 Super, recorded in
log/registry/status/meta. QA failure is not a model failure. Vision
stays on Super VL. Dry-tested; live proof awaits the next build.

## Planning chat is BYOK-local, approval-gated (owner, 2026-12-30)
Static Pages cannot hold secrets: chat keys live only in the owner's
browser localStorage, minimal GitHub token (manager-app only, Issues +
Actions write). Planning mode builds nothing; draft + separate approval
opens the issue as ohadiyy, keeping the author gate. Live answers come
from status.json/run data only. Rerun is labelled rerun, not resume.

## No lessons for the builder (owner, 2026-12-31)
lessons() returned only the first 3000 chars of this file (4000 in the
OpenCode context), so the builder saw only the oldest lessons,
including cancelled rules (thinking off, no fallback, 120s silence),
and never the newer ones. Owner decision: remove lesson injection
entirely rather than curate it. Gates/packet/skills unchanged.

## Builder + critic only (owner, 2026-12-31)
Planning moved to the chat with Ohad; the issue is the plan/spec.
Internal planner/researcher/designer/tester agents, mockup and
builder packet removed from the run. One OpenCode builder (Ultra,
high thinking) + one critic (mechanical gates, then vision judge
against the issue plan, one focused repair). Deterministic Type
routing, stub types stop visibly, APK explicit only, 503-publish
marked, visible model fallback, no lessons to the builder.
