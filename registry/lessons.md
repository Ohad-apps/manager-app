# Lessons

Each lesson is loaded into the builder context only when relevant to the task.
Builder context is scoped: spec + relevant lessons + target folder. Never the whole repo.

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

## Repo threshold
- Small generated sites live in isolated `apps/<slug>/` folders here. Complex/large projects (CAD-scale, APK, Godot/Unity) get their own repo; the gallery indexes both.
