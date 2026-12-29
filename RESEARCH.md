# Factory design: research evidence

Every architectural choice below cites a study or official doc found
2026-12-29. Ideas without evidence were discarded (listed at the end).

## One lead writer, helpers around it (not parallel writers)

- Anthropic, "How we built our multi-agent research system" (2025):
  multi-agent wins on breadth-first parallelizable research (~15x tokens),
  but "most coding tasks involve fewer truly parallelizable tasks than
  research" and agents coordinate poorly in real time.
  https://www.anthropic.com/engineering/multi-agent-research-system
- Kim et al., "Towards a Science of Scaling Agent Systems" (Google
  Research/DeepMind/MIT, 180 configurations): centralized coordination
  +80.8% on parallelizable tasks, but every multi-agent variant degraded
  sequential tasks by 39-70%; independent agents amplify errors 17.2x,
  centralized validation contains it to 4.4x.
  https://arxiv.org/pdf/2512.08296v2.pdf?download=1
- "When Are Parallel Subagents Effective for Coding?" (2026, NL2Repo +
  ProgramBench): parallel subagents add only 1-5 points at up to 3.8x
  cost on random tasks; gains come from self-checking, fresh context and
  modularity, not parallelism itself. https://arxiv.org/html/2611.33893

Factory consequence: researcher + designer in parallel (independent,
parallelizable), ONE lead builder writes all code, tester/critic verify
the frozen artifact. No parallel code writers.

## Skeleton-first: builder fills a locked template

- "Empirical Study for Structured Output Control in LLMs for Software
  Engineering" (9 models, ~243k generations): template-forced generation
  makes structural failures rarer (wrong values become the remaining
  failure, so value checks still needed); format acceptance and task
  correctness must be evaluated separately. https://arxiv.org/pdf/2606.09395
- Constrained fill-in-the-middle decoding reduces syntax errors in
  recommended code. https://arxiv.org/pdf/2402.17988

Factory consequence: originally designer mockup as locked skeleton,
builder JS only. OWNER OVERRIDE 2026-12-29: skeleton cancelled; mockup
is reference only and the builder writes the full file. The locked-id
contract and all execution/visual gates below remain the guardrails.

## Static gates before execution

- ESLint `no-undef` official docs: undeclared-variable references locate
  potential ReferenceErrors from misspellings/implicit globals.
  https://eslint.org/docs/v8.x/rules/no-undef

Factory consequence: static gates (missing ids, undefined functions,
node --check syntax) run before any screenshot or vision spend, naming
exact offenders.

## Execution feedback, bounded repairs, fresh resample

- "Inducing Code Change in LLM Self-Debugging" (9,790 programs, 6
  models): concrete first-failure feedback beats failure status alone by
  ~13 points; an explicit "code must change" instruction adds repair
  gains; repeated revision helps with sharply diminishing returns.
  https://mdpi-res.com/d_attachment/ai/ai-07-00392/article_deploy/ai-07-00392.pdf?version=1790821138
- "How Many Tries Does It Take? Iterative Self-Repair" (7 models):
  self-repair gains concentrate in the first two rounds; syntax/name
  errors repair at much higher rates than logic errors; explain-then-fix
  prompting adds up to +5.5 points for capable models.
  https://arxiv.org/html/2604.10508v1
- "Try Again, Don't Look Back" (placebo-controlled, small models):
  conditioning on failed code anchors the model (33-68% near-identical
  retries); blind resampling wins below 7B and ties at 7B at 2.5-5.5x
  fewer tokens. Scale caveat: our builder is larger, so this is used
  only as the last attempt after two anchored failures.
  https://arxiv.org/html/2607.26117v1
- Olausson et al., "Is Self-Repair a Silver Bullet?" (ICLR 2024):
  self-repair must beat equal-budget resampling to justify itself;
  diverse initial samples matter.

Factory consequence: max 2 repairs with concrete problems + must-change
+ diagnosis comment; final attempt is a fresh resample without the
failed code, only the failure summary.

## Visual feedback: render, one prioritized target, history

- RubSE, "Rubrics as Visual-Repair Context" (6 VLMs, 3 UI-to-code
  benchmarks): code quality cannot be judged from tokens alone; render
  and compare to target; one prioritized repair target per round with
  selected-target history beats naive self-evolution (visual repair
  coupling: local edits degrade faithful regions).
  https://arxiv.org/html/2608.24138
- WebWorld: VLM proposer+judge in screenshot space is a poor proxy for
  working behavior; browser re-execution under user actions is the
  counterparty that cannot be fooled. https://arxiv.org/html/2608.30530

Factory consequence: Playwright screenshots vs mockup, one focused fix,
defect history fed to repairs, plus deterministic interaction test
(click controls, canvas pixel check) that no judge opinion can override.

## Acceptance tests + decomposition in the spec

- Test-driven prompting / TDD-Agent studies: tests as context improve
  generation, most on non-trivial logic; test-first with iterative
  execution feedback beats vanilla. https://aclanthology.org/2026.eacl-long.70.pdf
- Least-to-most prompting (Zhou et al., ICLR 2023): decompose complex
  problem into ordered subproblems, solve sequentially.
  https://arxiv.org/abs/2205.10625

Factory consequence: researcher spec carries 4-7 observable acceptance
tests; builder prompt lists them and an ordered implementation section
plan. (Transfer caveat: least-to-most evidence is reasoning tasks, so
this is a prompt structure, not a claimed measured gain here.)

## Discarded for lack of evidence / contrary evidence

- Parallel code writers for one app (contrary evidence above).
- More repair rounds beyond 2 (diminishing returns evidence).
- Critic veto / debate between agents (no supporting evidence found;
  advisory only stays).
- Bigger screenshots for the judge (no evidence; downscale kept for
  speed/reliability, layout judgment is the task).
- Canvas drawing spec / genre palette direction in prompts (2026-12-29:
  no evidence found in this research for either; not added. The visual
  judge vs mockup + interaction/pixel gates are the evidenced route.)

## Deterministic orchestrator + typed plan (2026-12-29)

- Centralized coordination contains error amplification (4.4x vs
  17.2x independent) and wins on parallelizable work; sequential
  coding degrades under multi-agent variants (Kim et al. above).
  Anthropic's production system: multi-agent ~15x chat tokens, and
  coding has fewer truly parallelizable parts than research.
  https://www.anthropic.com/engineering/multi-agent-research-system
- Spotify Honk: deterministic verifiers the agent cannot bypass,
  filtered error output, LLM judge on top; worst failure is
  CI-passing but functionally wrong code.
  https://engineering.atspotify.com/2025/12/feedback-loops-background-coding-agents-part-3
- OpenHands: chronological event stream as state, small action
  space, built-in benchmark evaluation.
  https://ai-infrastructure.net/openhands-platform/

Factory consequence: `scripts/orchestrator.py` is deterministic code.
A planner (high thinking) fills a typed plan JSON (project_type,
genre_skill, 4-7 acceptance tests, implementation order, risks,
estimated requests) BEFORE researcher/designer; schema validation is
deterministic, one concrete-feedback repair, then a visible stop.
Plan is recorded in `plans/issue-<n>.json` (event stream) and posted
as an issue comment. Project types: `web` fully supported,
`game-web` on the web pipeline, `android-apk`/`rust`/`godot` are a
visible stub (plan recorded, Ohad asked on the issue, never silently
built as web), `unknown` asks Ohad. An explicit `Type:` line in the
issue is a hard constraint the planner may not contradict.

## Rate pacing: 40 requests/minute token bucket (2026-12-29)

- Tokens are unlimited for this factory; the binding constraint is
  NVIDIA's 40 requests/minute. Every model call, retry and parallel
  helper counts against the same limit.
- Token bucket: capacity = allowed burst, refill = sustained rate,
  lazy refill from two numbers (tokens, last refill); a refused
  request is told when to return (429 + Retry-After, RFC 6585).
  https://bitsandtheory.com/lessons/system-design-fundamentals/building-blocks/rate-limiting
  https://algocademy.com/link/?design=rate-limiting

Factory consequence: one shared bucket in the build job, capacity 2
(admit the researcher+designer parallel pair instantly) + refill
38/minute, so no 60-second window can exceed 40 admissions. Calls
queue visibly in the log/status instead of bursting into 429;
existing 429/502/503 backoff honoring Retry-After stays. Request
count and observed/peak rate are reported in status.json, meta.json
and issue comments. Dry-tested with a fake clock
(scripts/test_orchestrator.py): max 40 admissions in any 60s window
over a simulated 10 minutes.

## Internal benchmark suite (2026-12-29)

- SWE-bench: fixed real-issue tasks, execution-based grading,
  resolved/unresolved verdict, failure analysis by stage.
  https://app.cochat.ai/papers/10.48550/arxiv.2310.06770
- SWE-bench failure studies: most failures concentrate in
  iteration/validation loops and strategy synthesis, so track the
  failing stage, not only pass/fail. https://arxiv.org/html/2509.13941v1

Factory consequence: `benchmarks/benchmarks.json` fixes three tasks
(evolution issue #1, city issue #3, small dashboard
benchmark-dashboard) with acceptance criteria. `scripts/benchmark.py`
+ `.github/workflows/benchmark.yml` (workflow_dispatch) dispatch
builds sequentially (never on top of an active build), then record
result, failing stage, model requests and judge status in
`benchmarks/results.json`. A benchmark passes only if publish
succeeds with the visual judge actually run; judge skipped blocks
publish (publish.py) unless Ohad gives the one-time
allow_unjudged_publish flag, which is marked in the issue comment.
