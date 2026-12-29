#!/usr/bin/env python3
"""GitHub App auth for the publish job (replaces the PAT when installed).

Owner setup (exact steps in GITHUB_APP.md): create a GitHub App owned by
Ohad-apps, install it on the org (all repositories), then add secrets
MANAGER_GITHUB_APP_ID, MANAGER_GITHUB_APP_PRIVATE_KEY (PEM contents) and
optionally MANAGER_GITHUB_APP_INSTALLATION_ID to manager-app.

Until those secrets exist, publish falls back to MANAGER_GITHUB_TOKEN
(PAT) and logs that visibly. The app token is short-lived (~1h),
installation-scoped, and never exists in the build/model job.
JWT signing uses openssl (preinstalled on runners), no new deps.
"""
import base64, json, os, subprocess, tempfile, time, urllib.request
from pathlib import Path


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id, private_key_pem):
    now = int(time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps(
        {"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode())
    signing_input = f"{header}.{payload}".encode()
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(private_key_pem)
        key_path = f.name
    try:
        r = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input, capture_output=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError("openssl JWT signing failed: "
                               + r.stderr.decode()[:200])
        return f"{header}.{payload}.{_b64(r.stdout)}"
    finally:
        Path(key_path).unlink(missing_ok=True)


def _api(method, path, token, body=None):
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


def installation_token(org="Ohad-apps"):
    """Return (token, source) or (None, reason). Never prints secrets."""
    app_id = os.environ.get("MANAGER_GITHUB_APP_ID", "").strip()
    key = os.environ.get("MANAGER_GITHUB_APP_PRIVATE_KEY", "").strip()
    if not app_id or not key:
        return None, "GitHub App secrets not set"
    jwt = app_jwt(app_id, key)
    inst_id = os.environ.get(
        "MANAGER_GITHUB_APP_INSTALLATION_ID", "").strip()
    if not inst_id:
        inst = _api("GET", f"/orgs/{org}/installation", jwt)
        inst_id = str(inst["id"])
    data = _api("POST", f"/app/installations/{inst_id}/access_tokens", jwt)
    return data["token"], f"GitHub App installation {inst_id}"


def resolve_publish_token(pat):
    """App token when configured, else PAT. Source is always logged."""
    try:
        token, source = installation_token()
    except Exception as e:
        print(f"GitHub App token failed ({e}); falling back to PAT "
              "(visible, not silent)")
        token, source = None, str(e)
    if token:
        print(f"publish auth: {source} (short-lived, org-scoped)")
        return token, source
    if pat:
        print("publish auth: MANAGER_GITHUB_TOKEN PAT fallback "
              f"({source}); see GITHUB_APP.md to switch")
        return pat, "PAT fallback"
    return "", "no publish credentials"
