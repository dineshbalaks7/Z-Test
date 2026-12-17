# Z-Test

A local AI testing workspace using React, TypeScript, Vite, FastAPI, LangGraph, Playwright, Groq and SQLite. Discover an authorised website, review a test plan, run its immutable approved scope, investigate evidence and export findings.

The product includes registration, a six-step testing wizard, live execution, Bug Explorer, deterministic health insights, Ask Z-Test, explicit retest approvals and PDF/JSON reports. See [delivery notes](docs/DELIVERY.md) for the audit, architecture, APIs, test results and limitations.

## Install on Windows

Use Python 3.11+ and Node 20+. From PowerShell in E:\Z-Test:

```powershell
py -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
backend/.venv/Scripts/python.exe -m playwright install chromium
Copy-Item .env.example .env
cd frontend
npm.cmd ci
npm.cmd run build
cd ..
```

Configure GROQ_API_KEY locally for live planning. The existing model is preserved. Secrets, databases and browser artifacts are excluded from Git.

## Run a zero-token demonstration

Open three terminals at the project root; run one command in each:

```powershell
.\start-demo-site.cmd
.\start-demo-backend.cmd
.\start-frontend.cmd
```

Open **http://127.0.0.1:5173**. Backend: **http://127.0.0.1:8000**, API documentation: `/docs`. Synthetic target: **http://127.0.0.1:8765**.

The demo backend explicitly uses a **scripted mock planning provider**, disables live RCA/healing model calls and restricts browser origins to the demo target. Discovery, browser actions, assertions, evidence and deterministic RCA run for real. Generated demo case descriptions identify scripted planning. It is not a live AI demonstration.

For normal Groq-backed use, configure `.env` and run `start-backend.cmd` instead. Set BROWSER_ALLOWED_ORIGINS or ALLOWED_TARGET_DOMAINS to your authorised targets. Local targets also require BROWSER_ALLOW_LOCALHOST=true in development/testing. PLANNING_LLM_ENABLED=false provides discovery-derived deterministic cases without AI generation.

## Database

Startup scripts apply pending migrations. To run explicitly from backend:

```powershell
.venv/Scripts/python.exe -m alembic current
.venv/Scripts/python.exe -m alembic upgrade head
```

The additive f12a_workspace migration follows Module 10, adding only conversation and approval tables. It preserves existing records. Back up important databases before manual migration operations.

## Demo walkthrough

1. Open New Test. Name the app, enter http://127.0.0.1:8765 and confirm authorisation.
2. Enter: `Verify navigation, customer creation must show Customer created successfully, service health must show All systems operational, Locator lab save preferences must show Saved successfully.`
3. Discover, inspect the map, generate the plan and expand cases to review data, steps and assertions.
4. Review and approve the immutable scope. Before execution, demonstrate a changed locator:

   ```powershell
   Invoke-WebRequest -Method Post http://127.0.0.1:8765/control/change-locator
   ```

5. Start execution. Monitor events, results and any action approvals; approve expected actions then resume.
6. Open Health & Insights and Bug Explorer. The demo deliberately fails customer creation and service availability, including a controlled HTTP 503. A minimum-length boundary can also fail because browser programmatic filling does not activate native minlength validation in every case.
7. Ask Z-Test for summary, health, failed assertions, network errors, screenshots, healing or RCA. Expand retrieved records to open evidence.
8. In Test History, select failures, confirm the safe environment/preconditions, prepare the retest and explicitly confirm the exact scope. Original results remain intact.
9. Download PDF/JSON from Reports. A passing retest is one observation, not proof of a permanent fix.

The separate demo has synthetic login, customer validation, search, navigation, controlled faults and a locator-change control. Restart its server to reset the locator. It stores no real credentials or customer data.

## Tests

```powershell
cd frontend
npm.cmd run build
cd ../backend
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -m pytest tests/test_product_browser.py -q
.venv/Scripts/python.exe -m pytest tests/test_workspace.py -q
```

The browser test starts isolated target/frontend/backend servers, creates data through the actual React UI, uses mocked planning responses and saves screenshots, PDF and measured results under docs/test-artifacts. It requires a frontend build. No live Groq tokens are consumed. A live smoke test must be separately authorised.

Verified result: **109 tests passed**, including the actual React/Chromium workflow. A bounded live-provider smoke test is prepared at `backend/scripts/live_groq_smoke.py`; after explicit authorisation, run `python -m scripts.live_groq_smoke --allow-live` from backend using its virtual environment. It reports actual provider usage and starts no browser execution.

## Troubleshooting

- Python access denied: recreate the virtual environment with an accessible Python installation. Windows Store Python may require sandbox permission.
- PowerShell blocks npm.ps1: use npm.cmd, as the scripts do.
- Chromium missing: run `.venv/Scripts/python.exe -m playwright install chromium` from backend.
- Missing tables: run alembic upgrade head from backend. Relative SQLite paths resolve from the current directory.
- Target blocked: verify allowlists and localhost/private-network settings. Registration does not bypass security checks.
- CORS/network errors: frontend VITE_API_BASE_URL defaults to http://127.0.0.1:8000/api/v1. Add the UI origin to CORS_ORIGINS. Rebuild after frontend environment changes.
- Groq errors: check the local key/provider limits. Use the explicit demo command for token-free scripted planning.
- Groq rate limit during planning: new jobs keep discovery-derived deterministic cases and show a limited-coverage warning. On an already failed wizard step, click **Continue without AI** to create a fresh draft from the same discovery and requirements, with zero Groq calls. Review and approval are still required. Provider cooldowns longer than ten seconds are not retried early; degraded drafts are not cached as full AI plans.
- Awaiting approval: decide on the displayed action then resume; cancellation remains available.
- Missing evidence: artifacts may be optional, restricted, expired or still finalising. Missing optional evidence does not alter outcomes.
- Older execution missing from selectors: dashboard shows the latest 20; the existing execution API supports pagination.

This is a trusted **single-user localhost prototype**. Owner headers scope local data; they are not multi-user authentication. Do not expose it directly to the internet. No Docker, paid hosting, embeddings or additional agent framework is required.
