#!/usr/bin/env python3
"""OpenCode lead builder for the manager factory (owner 2026-12-29).

Isolation contract:
- Runs ONLY in the build job, in a workspace OUTSIDE the manager repo.
- Subprocess environment is a whitelist: NVIDIA_API_KEY is the only
  secret. No GITHUB_TOKEN / GH_TOKEN / MANAGER_* ever reaches OpenCode.
- File allowlist enforced twice: OpenCode permission rules (edit only
  index.html/style.css/app.js, bash only `node --check app.js`,
  external_directory/webfetch/task denied) AND a deterministic
  post-run workspace validation before any gate reads the files.
- Budgets: agent steps cap in config (model requests), silence
  watchdog, and a per-attempt wall-clock budget. Gates, visual judge
  and publish job are unchanged and stay outside OpenCode.

OpenCode headless (docs opencode.ai/v1): `opencode run --auto
--format json --dir <ws> -m provider/model <prompt>`; custom
OpenAI-compatible provider via opencode.json `provider` +
`@ai-sdk/openai-compatible`, apiKey from `{env:NVIDIA_API_KEY}`.
"""
import json
import os
import select
import signal
import subprocess
import time
from pathlib import Path

ALLOWED_FILES = ("index.html", "style.css", "app.js")
CONTEXT_DIR = "context"
MAX_FILE_BYTES = 600_000
PROVIDER_ID = "nvidia-build"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_STEPS = 28
REPAIR_STEPS = 16
DEFAULT_TIMEOUT_S = 30 * 60
SILENCE_S = 600  # OpenCode emits events per step, not per token;
# a long Nemotron generation is silent between step events
# Owner 2026-12-29: builder thinks too (layout planning before code).
# Bounded per step so thinking cannot eat the whole output budget;
# reasoning events count as alive for the silence watchdog.
REASONING_BUDGET = 8192  # HIGH thinking (owner 2026-12-30)
OUTPUT_LIMIT = 24576


def make_config(model, steps=DEFAULT_STEPS):
    """opencode.json (V1 format) for the isolated builder."""
    edit = {"*": "deny"}
    read = {"*": "deny", "context/*": "allow",
            "*/context/*": "allow"}  # permission patterns match
    # absolute paths, so bare context/* never matched (run 52586047732)
    for name in ALLOWED_FILES:
        edit[name] = "allow"
        edit["./" + name] = "allow"
        edit["*/" + name] = "allow"
        read[name] = "allow"
        read["./" + name] = "allow"
        read["*/" + name] = "allow"
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{PROVIDER_ID}/{model}",
        "provider": {
            PROVIDER_ID: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "NVIDIA Build (factory)",
                "options": {
                    "baseURL": NVIDIA_BASE_URL,
                    "apiKey": "{env:NVIDIA_API_KEY}",
                },
                "models": {model: {
                    "name": model,
                    "tool_call": True,
                    "reasoning": True,
                    "interleaved": {"field": "reasoning_content"},
                    "limit": {"context": 131072,
                              "output": OUTPUT_LIMIT},
                    "options": {
                        "chat_template_kwargs": {
                            "enable_thinking": True,
                            "reasoning_budget": REASONING_BUDGET,
                        },
                        "reasoning_budget": REASONING_BUDGET,
                    },
                }},
            }
        },
        "permission": {
            "edit": edit,
            "read": read,
            "bash": {"*": "deny",
                     "node --check app.js": "allow",
                     "node --check ./app.js": "allow",
                     "*node --check app.js*": "allow"},
            "external_directory": "deny",
            "webfetch": "deny",
            "websearch": "deny",
            "task": "deny",
            "doom_loop": "deny",
        },
        "agent": {
            "build": {"steps": int(steps), "temperature": 0.4},
        },
        "share": "disabled",
        "autoupdate": False,
    }


def scrubbed_env(api_key, home, config_path):
    """Whitelist environment: NVIDIA key only, no GitHub anything."""
    home = Path(home)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "NVIDIA_API_KEY": api_key or "",
        "OPENCODE_CONFIG": str(config_path),
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "CI": "true",
        "TERM": "dumb",
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }
    assert not any(k.startswith(("GITHUB", "GH_", "MANAGER"))
                   for k in env), "github credential leaked into env"
    return env


def validate_workspace(workspace):
    """Deterministic allowlist check. Returns (problems, files dict)."""
    ws = Path(workspace)
    problems, files = [], {}
    if not ws.is_dir():
        return [f"opencode workspace missing: {ws}"], files
    for entry in sorted(ws.iterdir()):
        if entry.name == CONTEXT_DIR and entry.is_dir() \
                and not entry.is_symlink():
            continue
        if entry.name in (".opencode",) and entry.is_dir():
            continue
        if entry.name not in ALLOWED_FILES:
            problems.append(
                f"opencode wrote non-allowlisted path: {entry.name}")
            continue
        if entry.is_symlink() or not entry.is_file():
            problems.append(f"opencode output is not a plain file: "
                            f"{entry.name}")
            continue
        if entry.stat().st_size > MAX_FILE_BYTES:
            problems.append(f"{entry.name} too large "
                            f"({entry.stat().st_size} bytes)")
            continue
        files[entry.name] = entry.read_text(errors="replace")
    for name in ALLOWED_FILES:
        if name not in files and not any(name in p for p in problems):
            problems.append(f"opencode did not produce {name}")
    return problems, files


def parse_event(line):
    try:
        return json.loads(line)
    except Exception:
        return None


def run_opencode(prompt, workspace, model, api_key,
                 steps=DEFAULT_STEPS, timeout_s=DEFAULT_TIMEOUT_S,
                 silence_s=SILENCE_S, session_id=None,
                 binary="opencode", log=print):
    """One bounded OpenCode run. Returns stats dict; raises on
    timeout/silence/nonzero exit with the tail of the log."""
    ws = Path(workspace)
    ws.mkdir(parents=True, exist_ok=True)
    home = ws.parent / "opencode-home"
    home.mkdir(parents=True, exist_ok=True)
    config_path = home / "opencode.json"
    config_path.write_text(json.dumps(make_config(model, steps), indent=1))
    env = scrubbed_env(api_key, home, config_path)
    cmd = [binary, "run", "--auto", "--format", "json",
           "--dir", str(ws), "-m", f"{PROVIDER_ID}/{model}",
           "--agent", "build"]
    if session_id:
        cmd += ["--session", session_id]
    cmd.append(prompt)
    log(f"opencode builder: steps<={steps} timeout={timeout_s}s "
        f"silence={silence_s}s thinking=on "
        f"reasoning_budget={REASONING_BUDGET}/step model={model} "
        f"env_keys={sorted(env)} (no github token)")
    proc = subprocess.Popen(
        cmd, cwd=str(ws), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
        start_new_session=True)
    stats = {"steps": 0, "tokens": 0, "session_id": session_id,
             "tool_calls": 0, "errors": [], "reasoning_chars": 0,
             "thinking": True, "reasoning_budget": REASONING_BUDGET}
    tail, start, last_out = [], time.time(), time.time()
    try:
        while True:
            if proc.poll() is not None:
                for line in proc.stdout or []:
                    _consume(line, stats, tail, log)
                break
            ready, _, _ = select.select([proc.stdout], [], [], 5)
            if ready:
                line = proc.stdout.readline()
                if line:
                    last_out = time.time()
                    _consume(line, stats, tail, log)
                    continue
            now = time.time()
            if now - last_out > silence_s:
                raise TimeoutError(
                    f"opencode silent {silence_s}s (watchdog), "
                    f"steps={stats['steps']}")
            if now - start > timeout_s:
                raise TimeoutError(
                    f"opencode exceeded time budget {timeout_s}s, "
                    f"steps={stats['steps']}")
    except BaseException as e:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
        e.stats = stats  # caller counts steps + may visibly fall back
        raise
    stats["seconds"] = round(time.time() - start, 1)
    stats["returncode"] = proc.returncode
    if proc.returncode != 0:
        err = RuntimeError(
            f"opencode exited {proc.returncode}: "
            + " | ".join(tail[-6:])[:600])
        err.stats = stats
        raise err
    if stats["errors"]:
        err = RuntimeError("opencode error event: "
                           + "; ".join(stats["errors"])[:400])
        err.stats = stats
        raise err
    return stats


def _consume(line, stats, tail, log):
    line = (line or "").rstrip("\n")
    if not line.strip():
        return
    tail.append(line[:300])
    ev = parse_event(line)
    if not ev:
        log("opencode:", line[:300])
        return
    if ev.get("sessionID"):
        stats["session_id"] = ev["sessionID"]
    kind = ev.get("type")
    part = ev.get("part") or {}
    if kind == "step_finish":
        stats["steps"] += 1
        toks = (part.get("tokens") or {}).get("total") or 0
        stats["tokens"] += int(toks)
        log(f"opencode step {stats['steps']} finish "
            f"reason={part.get('reason')} tokens={toks}")
    elif kind == "tool_use":
        stats["tool_calls"] += 1
        state = part.get("state") or {}
        log(f"opencode tool {part.get('tool')} "
            f"status={state.get('status')} "
            f"{str(state.get('error') or '')[:160]}")
    elif kind == "error":
        err = ev.get("error") or {}
        msg = ((err.get("data") or {}).get("message")
               or err.get("name") or str(err))[:200]
        stats["errors"].append(str(msg))
        log("opencode ERROR:", msg)
    elif kind == "text":
        text = (part.get("text") or "").strip()
        if text:
            log("opencode text:", text[:300])
    elif kind == "reasoning":
        # Thinking output = alive (watchdog resets on any line);
        # stream a bounded preview so long thinking is visible.
        text = part.get("text") or ""
        stats["reasoning_chars"] = stats.get("reasoning_chars", 0) \
            + len(text)
        if text.strip():
            log("opencode reasoning:", text.strip()[:200])
