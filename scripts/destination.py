#!/usr/bin/env python3
"""Destination parsing/validation shared by preflight, build and publish.

The manager UI encodes the chosen destination in the issue body:

    <!-- manager-destination
    {"mode": "new", "repo": "my-app"}
    -->

mode "new":      create exactly Ohad-apps/<repo> (name Ohad picked).
                 If taken at publish time we fail visibly, never rename.
mode "existing": agents work on existing Ohad-apps/<repo> at its root.
                 No folder option (Ohad removed it 2026-12-28).
Legacy issues without the block default to a new repo named from the title.
"""
import json, re

ORG = "Ohad-apps"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
BLOCK_RE = re.compile(r"<!--\s*manager-destination\s*(\{.*?\})\s*-->", re.S)


def valid_repo_name(name):
    return bool(name) and bool(REPO_RE.match(name)) and name not in (".", "..") \
        and not name.lower().endswith(".git") and ".." not in name


def slugify(text):
    text = re.sub(r"^\[manager\]\s*", "", (text or "").strip().lower())
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:48] or "app"


def parse_destination(body, title=""):
    """Return dict(mode, repo, explicit). Raises ValueError visibly."""
    m = BLOCK_RE.search(body or "")
    if not m:
        return {"mode": "new", "repo": slugify(title), "explicit": False}
    try:
        data = json.loads(m.group(1))
    except Exception as e:
        raise ValueError(f"destination block is not valid JSON: {e}")
    mode = data.get("mode")
    repo = str(data.get("repo", "")).strip()
    if mode not in ("new", "existing"):
        raise ValueError(f"destination mode must be new/existing, got {mode!r}")
    if not valid_repo_name(repo):
        raise ValueError(f"invalid repo name: {repo!r} "
                         "(letters, digits, . _ - only, max 100)")
    return {"mode": mode, "repo": repo, "explicit": True}


def resolve_effective(dest, root=None):
    """Rerun of an issue whose 'new' repo the factory already created
    (it is in projects.json) is an in-place upgrade, not a name clash.
    A taken name that is NOT ours still fails visibly in preflight."""
    if dest["mode"] != "new":
        return dest
    try:
        import pathlib
        root = pathlib.Path(root) if root else \
            pathlib.Path(__file__).resolve().parent.parent
        data = json.loads((root / "projects.json").read_text())
        projects = data.get("projects", data) if isinstance(data, dict) else data
        known = {p.get("repo") or p.get("name") for p in projects}
    except Exception:
        known = set()
    if dest["repo"] in known:
        return {**dest, "mode": "existing", "rerun_upgrade": True}
    return dest


def site_url(dest):
    return f"https://ohad-apps.github.io/{dest['repo']}/"


def describe(dest):
    if dest["mode"] == "new":
        return f"ריפו חדש: {ORG}/{dest['repo']}"
    return f"ריפו קיים: {ORG}/{dest['repo']}"
