#!/usr/bin/env python3
"""Dry tests for opencode_builder: config, env scrub, allowlist,
event parsing, and a fake-binary run (no NVIDIA, no network)."""
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_builder as ocb

MODEL = "nvidia/nemotron-3-ultra-550b-a55b"  # primary (owner 2026-12-30)

# Config: NVIDIA OpenAI-compatible, edit allowlist, bash locked down.
cfg = ocb.make_config(MODEL, steps=12)
prov = cfg["provider"][ocb.PROVIDER_ID]
assert prov["npm"] == "@ai-sdk/openai-compatible"
assert prov["options"]["baseURL"] == "https://integrate.api.nvidia.com/v1"
assert prov["options"]["apiKey"] == "{env:NVIDIA_API_KEY}"
assert MODEL in prov["models"]
assert cfg["model"] == f"{ocb.PROVIDER_ID}/{MODEL}"
perm = cfg["permission"]
assert perm["edit"]["*"] == "deny"
for name in ocb.ALLOWED_FILES:
    assert perm["edit"][name] == "allow", name
    assert perm["edit"]["*/" + name] == "allow", name
assert perm["bash"]["*"] == "deny"
assert perm["bash"]["node --check app.js"] == "allow"
assert perm["external_directory"] == "deny"
assert perm["webfetch"] == "deny" and perm["task"] == "deny"
assert cfg["agent"]["build"]["steps"] == 12
assert perm["read"]["*/context/*"] == "allow"
# Builder thinking ON with bounded per-step reasoning budget.
mcfg = prov["models"][MODEL]
assert mcfg["reasoning"] is True and mcfg["tool_call"] is True
assert mcfg["interleaved"] == {"field": "reasoning_content"}
opts = mcfg["options"]
assert opts["chat_template_kwargs"]["enable_thinking"] is True
assert opts["chat_template_kwargs"]["reasoning_budget"] == \
    ocb.REASONING_BUDGET == 8192
assert opts["reasoning_budget"] == 8192
assert mcfg["limit"]["output"] >= ocb.REASONING_BUDGET + 8192

# Env scrub: even with GitHub tokens in the parent env, none pass.
os.environ["GITHUB_TOKEN"] = "x"
os.environ["MANAGER_GITHUB_TOKEN"] = "y"
os.environ["GH_TOKEN"] = "z"
env = ocb.scrubbed_env("nv-key", "/tmp/home", "/tmp/home/opencode.json")
assert env["NVIDIA_API_KEY"] == "nv-key"
assert not any(k.startswith(("GITHUB", "GH_", "MANAGER")) for k in env)

with tempfile.TemporaryDirectory() as td:
    ws = Path(td) / "ws"
    ws.mkdir()
    (ws / "context").mkdir()
    (ws / "context" / "spec.json").write_text("{}")
    # Missing files are problems.
    problems, files = ocb.validate_workspace(ws)
    assert len(problems) == 3, problems
    # Complete allowlisted output passes.
    (ws / "index.html").write_text("<html></html>")
    (ws / "style.css").write_text("body{}")
    (ws / "app.js").write_text("console.log(1)")
    problems, files = ocb.validate_workspace(ws)
    assert problems == [], problems
    assert set(files) == set(ocb.ALLOWED_FILES)
    # Extra file is rejected.
    (ws / "evil.py").write_text("x")
    problems, _ = ocb.validate_workspace(ws)
    assert any("evil.py" in p for p in problems), problems
    (ws / "evil.py").unlink()
    # Symlink output is rejected.
    (ws / "app.js").unlink()
    (ws / "app.js").symlink_to("/etc/passwd")
    problems, _ = ocb.validate_workspace(ws)
    assert any("app.js" in p for p in problems), problems

    # Fake opencode binary: writes the 3 files, emits JSON events,
    # and proves its env has no GitHub token.
    fake = Path(td) / "opencode"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "assert 'GITHUB_TOKEN' not in os.environ, os.environ.keys()\n"
        "assert 'MANAGER_GITHUB_TOKEN' not in os.environ\n"
        "assert os.environ.get('NVIDIA_API_KEY') == 'nv-key'\n"
        "ws = sys.argv[sys.argv.index('--dir') + 1]\n"
        "open(ws + '/index.html', 'w').write('<html>ok</html>')\n"
        "open(ws + '/style.css', 'w').write('body{margin:0}')\n"
        "open(ws + '/app.js', 'w').write('console.log(2)')\n"
        "print(json.dumps({'type': 'step_start', 'sessionID': 'ses_1',"
        " 'part': {}}))\n"
        "print(json.dumps({'type': 'reasoning', 'sessionID': 'ses_1',"
        " 'part': {'text': 'plan layout first'}}))\n"
        "print(json.dumps({'type': 'tool_use', 'sessionID': 'ses_1',"
        " 'part': {'tool': 'write', 'state': {'status': 'completed'}}}))\n"
        "print(json.dumps({'type': 'step_finish', 'sessionID': 'ses_1',"
        " 'part': {'reason': 'stop', 'tokens': {'total': 123}}}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    ws2 = Path(td) / "ws2"
    stats = ocb.run_opencode("build it", ws2, MODEL, "nv-key",
                             steps=5, timeout_s=30, silence_s=10,
                             binary=str(fake), log=lambda *a: None)
    assert stats["steps"] == 1 and stats["tokens"] == 123, stats
    assert stats["session_id"] == "ses_1" and stats["tool_calls"] == 1
    assert stats["thinking"] is True
    assert stats["reasoning_budget"] == 8192
    assert stats["reasoning_chars"] == len("plan layout first")
    problems, files = ocb.validate_workspace(ws2)
    assert problems == [], problems
    # Config written outside workspace, key not inside it.
    cfg_text = (Path(td) / "opencode-home" / "opencode.json").read_text()
    assert "nv-key" not in cfg_text and "{env:NVIDIA_API_KEY}" in cfg_text

print("opencode_builder dry tests OK")
