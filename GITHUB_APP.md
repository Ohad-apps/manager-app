# GitHub App instead of PAT — owner setup

Code path is live: `scripts/github_app.py` mints a short-lived
installation token in the publish/preflight jobs only. Until the
secrets below exist, publish falls back to `MANAGER_GITHUB_TOKEN`
(PAT) and logs that visibly. The build/model job never sees either.

## Exact setup (Ohad, one time, ~5 minutes)

1. Open https://github.com/organizations/Ohad-apps/settings/apps/new
2. GitHub App name: `manager-factory` (any unique name). Homepage URL:
   `https://ohad-apps.github.io/manager-app/`
3. Uncheck **Active** under Webhook (no webhook needed).
4. Repository permissions:
   - Administration: Read and write (create repos, Pages)
   - Contents: Read and write (push app files)
   - Workflows: Read and write (APK workflow in target repos)
   - Actions: Read and write (dispatch Pages/APK builds)
   - Pages: Read and write
   - Issues: Read and write
   - Metadata: Read-only (automatic)
5. Where can this GitHub App be installed: **Only on this account**.
6. Create the app. Note the **App ID** on its settings page.
7. Generate a private key (`.pem` download). Keep it out of chat/repos.
8. Install the app: app page → Install App → Ohad-apps → **All
   repositories** (includes future app repos).
9. Add secrets at
   https://github.com/Ohad-apps/manager-app/settings/secrets/actions
   - `MANAGER_GITHUB_APP_ID` = the App ID number
   - `MANAGER_GITHUB_APP_PRIVATE_KEY` = full contents of the `.pem`
   - `MANAGER_GITHUB_APP_INSTALLATION_ID` = optional; code looks it
     up from the org when absent.
10. Run any manager build. Preflight log must say
    `publish auth: GitHub App installation ...`. Then delete the
    `MANAGER_GITHUB_TOKEN` secret and revoke the PAT.

## Why

Installation tokens expire in ~1 hour, are scoped to the org/repos
the app is installed on, and are minted per publish job. A leaked
token dies quickly; a leaked PAT does not.
