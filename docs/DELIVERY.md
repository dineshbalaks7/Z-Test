# Delivery audit and implementation record

## Starting point and gaps

The repository contained substantial backend implementations through Module 10 and 94 existing tests. React navigation was a foundation shell with placeholder pages and a health-only dashboard. All files were initially untracked; no Git baseline was available. Existing project data was preserved.

| Module | Existing capability and disposition |
|---|---|
| 1 Foundation | FastAPI lifecycle, config, SQLAlchemy/SQLite, health, React routing existed. Added working product pages. |
| 2 Browser | Real Playwright, monitored actions, safe URLs, bounded sessions and cleanup; reused. |
| 3 Discovery | Bounded BFS, forms/maps/workflows, persistence and cancellation; reused. Fixed registration/discovery canonical URL mismatch creating duplicate app IDs. |
| 4 Planning | Structured Groq/mock output, deterministic cases, validation, budgets, immutable approval; reused. Added explicit offline/scripted demo selection and valid JSON context compaction. |
| 5 Orchestration | Single LangGraph with cancellation, bounded retries, approval interrupts and SQLite checkpoints; retained. Pinned exact plan versions and selected retest scope. |
| 6 Execution | Deterministic assertions, classification, isolation and expected/actual results; reused. |
| 7 Data | Generation, dataset approval, parameter expansion and immutable versions; reused. Runtime dataset loading pins recorded version. Unsafe parameter-instance retest expansion is blocked. |
| 8 Healing | Deterministic recovery, candidate checks, memory, optional model selection and verified recovery; reused and tested with changed locator. |
| 9 Evidence | Evidence session begins before browser creation; redacted telemetry, screenshots, retention and safe paths; reused. |
| 10 RCA | Existing rule/model analysis, evidence validation, competing hypotheses, severity and defect drafts; reused without extra prioritisation LLM calls. |

Initial test run: **93 passed, 1 failed in 173.64 seconds**. The existing healing/HITL failure passed alone in 18.24 seconds; it appeared timing-sensitive. Follow-up execution/health integration checks passed 9 tests in 27.82 seconds. New product checks passed 13 tests before the final combined verification. Final results are recorded below when complete.

The actual frontend test caught and resolved registration/discovery identity mismatch and checked the complete user flow. It also verified real deliberate failures and eligible verified healing, rather than treating file presence as proof of functionality. The full suite exposed the baseline healing failure as a terminal-status/task-release race: a finished execution could briefly occupy the single-execution slot and reject the next launch with HTTP 429. The coordinator now briefly joins terminal invocation cleanup before admitting another execution, retaining the concurrency limit. The final full suite passes.

## Files and major responsibilities

| Component | Files and responsibility |
|---|---|
| Product API | `backend/app/api/v1/endpoints/workspace.py`: registration, dashboard, insights, scoped conversations/tools, compare, retest approval, SSE and PDF/JSON. Mounted in existing router. |
| Insights | `backend/app/services/insights_service.py`: deterministic observed health, category scope, current-run defect grouping and investigation priority. |
| Assistant | `backend/app/services/assistant_service.py`: small LangGraph intent classifier, deterministic common routes, bounded optional Groq classification and fallback. |
| Persistence | `backend/app/models/workspace.py`, model exports and `alembic/versions/f12a_workspace.py`: conversation and single-use action approval tables only. |
| Execution integration | Existing `services/execution_service.py`, `agents/runtime.py`, `agents/nodes.py`, execution schemas: exact versions, selected scope, parent execution and preserved metadata. |
| Planning/config | Existing planning service/context builder/config: explicit mock/offline demo options, valid bounded JSON and validated thresholds/limits. |
| Frontend | `frontend/src/pages/Workspace.tsx`: shared scope, overview, apps, wizard, plans, live results, defects, insights, assistant, history and reports. |
| Frontend contracts/layout | `api/workspace.ts`, App, navigation, AppLayout, CSS: typed API use, product routing and responsive visual system. Original unused foundation views remain off active routing. |
| Demo | `demo/server.py`, `backend/app/demo_provider.py`: separate synthetic target and explicitly scripted provider grounded in actual discovery references. |
| Tests | `backend/tests/test_workspace.py`, `test_product_browser.py`: mathematics, scoping, approvals, fallback, migrations and actual React/Chromium flow. |
| Delivery | README, environment example, four root Windows startup scripts, this document and generated test artifacts. |

Backend architecture: FastAPI v1 routes → validated requests → existing services/repositories → SQLAlchemy/SQLite. The existing single execution LangGraph resolves approved data, opens isolated Playwright contexts, enforces action policies, performs assertions/healing, collects evidence and invokes existing RCA. No second browser engine was added. SSE reads persisted events; clients retain fallback polling.

Frontend architecture: existing React Router, TanStack Query, Axios, Lucide, Tailwind and Vite. Shared application/execution selection determines API scope. Components render recorded results and meaningful empty/error states. Detailed structured records remain expandable where specialised cards are not implemented.

```mermaid
flowchart TD
    A[Register authorised application] --> B[Bounded discovery and map]
    B --> C[Requirements and structured planning]
    C --> D[Review and immutable approval]
    D --> E[Approved scope and data resolution]
    E --> F[Start evidence session]
    F --> G[Existing LangGraph and Playwright actions]
    G --> H[Deterministic assertions]
    G --> I[Eligible bounded locator recovery]
    I --> H
    H --> J[Persist results and finalise evidence]
    J --> K[Existing RCA and defect drafts]
    K --> L[Health and Areas to Fix]
    L --> M[Reports and Ask Z-Test]
    M --> N[Prepare exact retest scope]
    N --> O[Explicit single-use approval]
    O --> E
```

This is a product flow diagram. Per-case RCA uses flushed evidence; execution-level finalisation also happens at termination. The diagram does not introduce another execution graph.

## Health score and prioritisation

`evaluated = passed + failed`. `health = round(passed / evaluated * 100, 2)` if evaluated > 0, otherwise None. A verified healed pass counts once. Blocked, skipped, cancelled, automation-error, inconclusive, pending and running outcomes are displayed separately and excluded.

`evaluation_coverage = round(evaluated / approved_planned_instances * 100, 2)` if planned > 0, otherwise None. Parameterised scope uses recorded dataset versions and selected rows. Completion and evaluation coverage are separate. Discovered website coverage is not inferred. Approved suites/categories define functionality groups; untested groups are Not Assessed. Critical defect warnings remain independent of score. Thresholds are configurable, initially 90/75/50 and 80% minimum evaluation coverage.

Areas group current execution defect drafts by functionality, failure category, suspected layer and available endpoint/requirement fingerprint metadata. Latest per-case drafts prevent repeated RCA versions multiplying counts. Deterministic ordering: severity → approved case business importance → affected test count → workflow interruption → evidence strength → stable ID. Severity and priority remain separate. Recommendations come from existing Module 10 findings. No extra LLM calls or application-wide impact claims are made.

## Ask Z-Test

Conversations persist application, execution, local owner, bounded messages, retrieved result components and approval references in SQLite. A small LangGraph chooses an intent deterministically or with one structured Groq classification call, no retries. Model output is restricted to an enum; the model does not choose SQL, arbitrary code, service arguments or evidence IDs. Backend code selects the scoped service/repository and builds grounded responses from retrieved data.

Supported retrieval operations: execution summary, health/category scores, Areas to Fix, defects, failed assertions, network errors, console errors, evidence links, existing RCA, healing counts, execution comparison, retest preparation and report downloads. Explicit defect IDs resolve only within the selected execution. Artifact downloads reuse validated stored IDs and existing ownership/path restrictions. Unsupported, timeout, rate-limit and invalid classification outputs return deterministic help. Common requests use zero model calls. No embeddings, vector database or new agent framework.

Prose is generated deterministically; no artificial streaming of model prose is claimed. Responses include text, structured records, evidence/report links and explicit approval cards. Backend conversation scope cannot be changed by website or user-injected model arguments. Owner headers provide local scope, not authenticated multi-user identity.

## Retest and reports

Retest preparation selects eligible recorded failures in a finished execution and enforces limits. Potential state-changing steps require explicit confirmation that a safe environment and approved preconditions are available. The expiring approval stores application, immutable plan version, dataset version, exact sorted test IDs and action risk. Atomic consumption prevents duplicate launches. The original approved engine creates a new execution with parent ID and selected case metadata; original outcomes stay intact. Existing precondition, approval and action checks still apply. Dataset retests are blocked until exact parameter-instance/replacement scope support is added, avoiding unsafe row cross-products.

ReportLab PDF reports wrap long text and paginate with footers. Summary includes current execution metrics, category coverage, exclusions, severity, investigation order and limitations. Defect sections distinguish observations and suspected causes, include reproduction steps and evidence references. Available masked nonrestricted screenshots are bounded and embedded. Downloads validate execution ownership and defect membership; JSON uses redacted data. Reports are generated on demand rather than duplicated in report metadata/files.

## API additions

All routes below use `/api/v1/workspace`. Existing Module 1–10 routes remain available.

| Method | Route | Purpose |
|---|---|---|
| GET/POST | `/applications` | List/register authorised targets |
| GET | `/dashboard` | Applications and recent owned executions |
| GET | `/executions/{id}/insights` | Health, categories, exclusions, severity and investigation queue |
| GET | `/executions/{id}/defects` | Existing defect drafts |
| GET | `/executions/{id}/compare/{other}` | Comparison with explicit scope compatibility |
| GET | `/executions/{id}/stream` | Bounded SSE event stream |
| POST | `/executions/{id}/retest` | Prepare exact approval scope |
| POST | `/approvals/{id}/confirm` | Consume explicit approval and launch existing engine |
| GET/POST | `/conversations` | List/create scoped conversations |
| POST | `/conversations/{id}/messages` | Route, retrieve and return grounded records |
| GET | `/executions/{id}/report` | PDF/JSON; optional defect selection |

Migration `f12a_workspace`, parent `3ede8502752f`, adds `assistant_conversations` and `workspace_action_approvals`. Upgrade/downgrade/re-upgrade are tested; upgrade was also applied to the existing local database without deleting application records. Health and Areas to Fix are calculated from existing records; retest links stay in preserved execution scope metadata.

## Security, limitations and remaining work

Preserved controls: target allowlists, restricted-IP/same-origin checks, action approvals, isolation, redaction, restricted artifacts, safe paths, execution/LLM limits and cleanup. No arbitrary assistant code/SQL, target source-code repair or new external service was added. Optional evidence and RCA do not replace original outcomes.

Known limitations: trusted single-user localhost identity; selectors show the most recent 20 executions; draft UI edits titles while full step/assertion editing remains in existing APIs; no encrypted persistent credential-management UI; no dataset replacement/parameter-instance retest UI; newer plan approval requires a newly prepared retest scope; no browser video claim; no comprehensive security/accessibility/website-coverage claim. Reports are synchronous and bounded. Some record details are expandable JSON. The assistant uses constrained intent routing with deterministic prose rather than unrestricted multi-tool model reasoning. No live Groq smoke test was run because explicit authorisation is required.

The priority is the verified complete local workflow. Remaining items above are limitations, not reported as completed functionality.

## Verification and performance

The production frontend build succeeds; initial bundle was approximately 421 kB JavaScript (133.5 kB gzip) and 34.4 kB CSS (8 kB gzip). Browser tests run actual React UI interactions against an isolated backend and synthetic target, with scripted model responses but real discovery, execution, assertions, healing, evidence and RCA. Screenshots, PDF and measured results are written under `docs/test-artifacts`.

One browser execution runs at a time by default. Screenshot capture remains failure/healing-focused; optional trace/video are disabled. Scoring/prioritisation and common assistant queries use no LLM calls. Actual live Groq token consumption during automated verification is **0**. Mock-provider accounting is synthetic and is not actual paid/provider consumption.

Final verification: **109 passed, 0 failed, 52 warnings in 160.61 seconds**. Warnings are existing/dependency collection and deprecation notices. The targeted healing/product/migration/browser run also passed **17 tests in 58.15 seconds**. The final frontend production build succeeded: JavaScript **421.97 kB / 133.66 kB gzip**, CSS **34.36 kB / 7.99 kB gzip**.

The actual Chromium product test verified registration, discovery, scripted structured planning, immutable approval, real browser execution, deliberate customer/API failures, verified locator healing, application health, Areas to Fix, assistant summary and evidence link retrieval, download of actual PNG evidence, PDF download containing embedded images, explicit retest approval, preserved original results, and mobile navigation. It asserts no browser page errors. The synthetic scope had **8 evaluated cases: 5 passed, 3 failed, health 62.5%, evaluation coverage 100%, one verified healing**. Selected failures were retested in a distinct linked execution; original pass/fail counts remained unchanged. The synthetic API deliberately returned HTTP 503.

Machine-readable evidence: `docs/test-artifacts/pytest-results.xml`, `browser-results.json` and `diagnostic.json`. Reviewable artifacts: `application-report.pdf`, `live-execution.png`, `health-insights.png`, `assistant.png`, `mobile-navigation.png`. These use synthetic isolated test data; their original execution databases/artifact URLs are temporary test fixtures, not seeded production records.

The existing local database is confirmed at **f12a_workspace (head)**. No migration/data blocker remains for the tested local workflow. Live Groq behavior has not been smoke-tested; `backend/scripts/live_groq_smoke.py` prepares one bounded classification call with explicit `--allow-live`, no retry, 128 output-token cap and measured provider usage. It was not run. The broader limitations above remain open and are not claimed as completed features.

## Follow-up: provider rate-limit recovery

A user encountered Groq throttling during requirement analysis. Planning now retains deterministic discovery-derived draft cases when requirement analysis or AI scenario generation is rate-limited/unavailable, with an explicit reduced-coverage warning and no further provider calls in that job. Degraded output is not reused as a cached full AI plan. The wizard offers **Continue without AI** for existing failed plans; it creates a new unapproved draft using the same discovery and requirements. A per-request `use_llm=false` flag is validated by Pydantic and separates offline/AI cache keys. Long Retry-After cooldowns are not shortened to an early retry. Tests explicitly mask local live Groq keys and use mocked provider errors.
