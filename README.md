<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:09090B,50:312E81,100:6366F1&height=220&section=header&text=Z-Test&fontSize=85&fontColor=FFFFFF&animation=fadeIn&fontAlignY=35&desc=Autonomous%20AI%20Software%20Testing%20Platform&descAlignY=60&descSize=18" width="100%" />

<a href="https://github.com/dineshbalaks7/Z-Test">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=22&duration=3000&pause=1000&color=818CF8&center=true&vCenter=true&width=800&lines=Discover.+Plan.+Execute.+Analyze.;AI-Powered+Software+Testing;Intelligent+Self-Healing+Automation;Evidence-Driven+Root+Cause+Analysis;Built+for+Modern+Engineering+Teams" alt="Typing SVG" />
</a>

<br/>

![Status](https://img.shields.io/badge/Status-Working_Prototype-22C55E?style=for-the-badge)
![Architecture](https://img.shields.io/badge/Architecture-Agentic_AI-6366F1?style=for-the-badge)
![Modules](https://img.shields.io/badge/Modules-10_Completed-8B5CF6?style=for-the-badge)
![Deployment](https://img.shields.io/badge/Deployment-Local_First-0EA5E9?style=for-the-badge)

<br/>

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square&logo=langchain&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-2EAD33?style=flat-square&logo=playwright&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Groq](https://img.shields.io/badge/Groq-F55036?style=flat-square)
![Vite](https://img.shields.io/badge/Vite-646CFF?style=flat-square&logo=vite&logoColor=white)

<br/>

**Discover applications. Generate intelligent test plans. Execute with confidence.**

**Find defects with evidence — not assumptions.**

[Overview](#-overview) •
[Features](#-key-features) •
[Architecture](#-system-architecture) •
[Installation](#-installation) •
[Demo](#-demo-walkthrough) •
[Testing](#-testing-and-verification)

</div>

---

## 🌐 Overview

**Z-Test** is a local-first, AI-powered software testing platform designed to simplify and automate web application testing.

Traditional software testing requires significant manual effort, repeated test scripting, continuous locator maintenance, and manual defect investigation.

Z-Test addresses these challenges by combining **Agentic AI, browser automation, deterministic validation, and human-in-the-loop approvals** into a unified testing workspace.

The platform transforms natural language testing requirements into reviewable test plans, executes approved scenarios through real browsers, captures failure evidence, and generates actionable software quality insights.

> **From a website URL to an evidence-backed software testing report — within a single intelligent workspace.**

---

## 🎯 Project Objectives

- Reduce repetitive manual software testing.
- Generate test scenarios from natural language requirements.
- Automatically discover website pages, forms, and workflows.
- Execute approved test cases using real browser automation.
- Recover from changed or broken element locators.
- Identify application defects using actual execution evidence.
- Distinguish software defects from automation failures.
- Provide actionable health insights and improvement recommendations.
- Enable conversational analysis through Ask Z-Test.
- Maintain human control over potentially sensitive actions.

---

## ✨ Key Features

| Feature | Description |
|:---|:---|
| 🌍 **Intelligent Website Discovery** | Automatically discovers authorised pages, forms, navigation paths, and application workflows. |
| 🧠 **AI Test Planning** | Converts natural language requirements into structured and reviewable test cases. |
| 🛡️ **Human-in-the-Loop** | Requires explicit approval before executing approved test scopes and sensitive actions. |
| ⚡ **Autonomous Execution** | Executes browser-based tests using LangGraph and Playwright. |
| 🔄 **Intelligent Self-Healing** | Recovers from changed element locators using deterministic, similarity-based, and bounded AI strategies. |
| 🧪 **Smart Test Data** | Generates synthetic data, boundary values, equivalence partitions, and pairwise combinations. |
| 📸 **Evidence Collection** | Captures screenshots, console errors, network failures, DOM snapshots, and execution timelines. |
| 🔍 **AI Root Cause Analysis** | Investigates failures using validated execution evidence. |
| 🐞 **Bug Explorer** | Provides structured defect drafts, severity, priority, and supporting evidence. |
| 📊 **Health & Insights** | Calculates deterministic application health scores and identifies areas requiring improvement. |
| 💬 **Ask Z-Test** | Enables conversational exploration of execution results and defects. |
| 🔁 **Linked Retesting** | Allows explicitly approved retesting while preserving original execution history. |
| 📄 **Report Generation** | Exports structured PDF and JSON testing reports. |
| 🔐 **Security Controls** | Includes origin restrictions, credential protection, redaction, and prompt injection safeguards. |

---

## 🏗 System Architecture

```mermaid
flowchart TD

    U["👤 User"] --> UI["React + TypeScript Workspace"]
    UI --> API["FastAPI Backend"]

    API --> DISC["Website Discovery Engine"]
    DISC --> MAP["Application Map"]

    MAP --> PLAN["Hybrid Test Planning"]
    PLAN <--> LLM["Groq LLM"]
    PLAN --> APPROVAL{"Human Approval"}

    APPROVAL -->|Approved| GRAPH["LangGraph Orchestrator"]
    APPROVAL -->|Revision Required| PLAN

    GRAPH --> EXEC["Playwright Browser Engine"]
    EXEC --> TARGET["Authorised Website"]

    EXEC --> ASSERT["Deterministic Assertions"]
    ASSERT --> RESULT{"Execution Result"}

    RESULT -->|Passed| EVIDENCE["Evidence Collection"]
    RESULT -->|Failed| HEAL["Self-Healing Engine"]

    HEAL -->|Recovery Possible| EXEC
    HEAL -->|Unresolved| EVIDENCE

    EVIDENCE --> RCA["Root Cause Analysis"]
    RCA <--> LLM

    RCA --> DB[("SQLite Database")]

    DB --> BUG["Bug Explorer"]
    DB --> HEALTH["Health & Insights"]
    DB --> ASK["Ask Z-Test"]
    DB --> REPORT["PDF / JSON Reports"]

    classDef frontend fill:#312E81,stroke:#818CF8,color:#FFFFFF
    classDef backend fill:#164E63,stroke:#22D3EE,color:#FFFFFF
    classDef ai fill:#581C87,stroke:#C084FC,color:#FFFFFF
    classDef security fill:#78350F,stroke:#FBBF24,color:#FFFFFF
    classDef storage fill:#14532D,stroke:#4ADE80,color:#FFFFFF

    class UI,BUG,HEALTH,ASK,REPORT frontend
    class API,DISC,MAP,EXEC,ASSERT,EVIDENCE backend
    class PLAN,GRAPH,LLM,HEAL,RCA ai
    class APPROVAL,RESULT security
    class DB storage
```

---

## 🔄 End-to-End Workflow

```mermaid
flowchart LR
    A["🌐 Discover"] --> B["🧠 Plan"]
    B --> C["🛡️ Approve"]
    C --> D["⚡ Execute"]
    D --> E["🔄 Heal"]
    E --> F["🔍 Analyze"]
    F --> G["📊 Report"]

    style A fill:#312E81,color:#FFFFFF
    style B fill:#4338CA,color:#FFFFFF
    style C fill:#92400E,color:#FFFFFF
    style D fill:#0369A1,color:#FFFFFF
    style E fill:#6D28D9,color:#FFFFFF
    style F fill:#0F766E,color:#FFFFFF
    style G fill:#15803D,color:#FFFFFF
```

| Stage | Responsibility |
|:---:|:---|
| `01` | Register an authorised application and configure testing requirements. |
| `02` | Discover application pages, forms, and interactive elements. |
| `03` | Generate structured test cases using deterministic rules and AI. |
| `04` | Review and approve an immutable test plan. |
| `05` | Execute approved scenarios through Playwright. |
| `06` | Recover from eligible locator failures using self-healing. |
| `07` | Collect and validate execution evidence. |
| `08` | Analyze failures and generate defect drafts. |
| `09` | Review health insights and interact with Ask Z-Test. |
| `10` | Approve retests and export reports. |

---

## 🧩 Implemented Modules

<div align="center">

![Progress](https://img.shields.io/badge/Implementation-10%2F10_Modules-22C55E?style=for-the-badge)

</div>

| Module | Component | Status |
|:---:|:---|:---:|
| 01 | Backend Foundation | 🟢 Completed |
| 02 | Browser Automation Engine | 🟢 Completed |
| 03 | Intelligent Website Discovery | 🟢 Completed |
| 04 | Hybrid AI Test Planning | 🟢 Completed |
| 05 | LangGraph Orchestration | 🟢 Completed |
| 06 | Test Execution & Assertions | 🟢 Completed |
| 07 | Intelligent Test Data Generation | 🟢 Completed |
| 08 | Self-Healing Engine | 🟢 Completed |
| 09 | Evidence Collection | 🟢 Completed |
| 10 | AI Root Cause Analysis | 🟢 Completed |
| + | Product Workspace | 🟢 Completed |
| + | Health & Insights | 🟢 Completed |
| + | Ask Z-Test | 🟢 Completed |
| + | Retest Approvals | 🟢 Completed |
| + | PDF / JSON Reporting | 🟢 Completed |

<details>
<summary><b>📦 Module 01 — Backend Foundation</b></summary>

- Modular FastAPI architecture.
- Centralized exception handling.
- Structured request logging.
- Environment configuration.
- Database and artifact storage.
- Health check endpoints.

</details>

<details>
<summary><b>🌐 Module 02 — Browser Automation Engine</b></summary>

- Playwright Chromium integration.
- Isolated browser contexts.
- Semantic locator resolution.
- Console and network monitoring.
- Masked screenshot capture.
- Browser lifecycle management.

</details>

<details>
<summary><b>🗺️ Module 03 — Intelligent Discovery</b></summary>

- Bounded breadth-first website crawling.
- Page classification.
- Form and input constraint extraction.
- Navigation and workflow discovery.
- Application map generation.
- Structural page fingerprinting.

</details>

<details>
<summary><b>🧠 Module 04 — Hybrid AI Test Planning</b></summary>

- Natural language requirement analysis.
- Discovery-grounded test generation.
- Deterministic smoke tests.
- AI-assisted scenario generation.
- Duplicate scenario detection.
- Risk classification.
- Immutable approved test plans.

</details>

<details>
<summary><b>🤖 Module 05 — LangGraph Orchestration</b></summary>

- Stateful execution workflow.
- 17-node StateGraph.
- Conditional execution routing.
- SQLite checkpoint persistence.
- Human approval interrupts.
- Pause, resume, and cancellation.
- Bounded execution limits.

</details>

<details>
<summary><b>⚡ Module 06 — Execution & Assertions</b></summary>

- Browser-based step execution.
- Precondition validation.
- UI and navigation assertions.
- Form and table validation.
- HTTP response validation.
- Structured execution outcomes.

</details>

<details>
<summary><b>🧪 Module 07 — Intelligent Test Data</b></summary>

- Synthetic data generation using Faker.
- Boundary Value Analysis.
- Equivalence partitioning.
- Pairwise test combinations.
- Semantic field identification.
- Runtime credential references.

</details>

<details>
<summary><b>🔄 Module 08 — Self-Healing</b></summary>

- Deterministic locator recovery.
- Similarity-based locator matching.
- Bounded LLM-assisted recovery.
- Opposite-intent safeguards.
- Human review for ambiguous matches.
- Original assertion preservation.

</details>

<details>
<summary><b>📸 Module 09 — Evidence Collection</b></summary>

- Screenshots.
- Optional video and browser traces.
- Sanitised network events.
- Console and JavaScript errors.
- DOM snapshots.
- Execution timelines.
- Evidence redaction and retention.

</details>

<details>
<summary><b>🔍 Module 10 — AI Root Cause Analysis</b></summary>

- Deterministic failure classification.
- Evidence-grounded AI analysis.
- Severity and priority classification.
- Duplicate defect detection.
- Structured defect drafts.
- Evidence validation.
- Analysis caching.

</details>

---

## 🧠 Agentic AI Architecture

Z-Test uses LangGraph to orchestrate a controlled, stateful testing lifecycle rather than allowing an unrestricted AI agent to interact with websites.

```mermaid
stateDiagram-v2
    [*] --> Initialize
    Initialize --> ValidateScope
    ValidateScope --> ObservePage
    ObservePage --> ExecuteAction
    ExecuteAction --> ValidateAssertion

    ValidateAssertion --> CaptureEvidence: Passed
    ValidateAssertion --> SelfHealing: Locator Failure
    ValidateAssertion --> CaptureEvidence: Assertion Failed

    SelfHealing --> ExecuteAction: Recovery Successful
    SelfHealing --> HumanReview: Ambiguous Recovery
    SelfHealing --> CaptureEvidence: Recovery Failed

    HumanReview --> ExecuteAction: Approved
    HumanReview --> CaptureEvidence: Rejected

    CaptureEvidence --> AnalyzeResult
    AnalyzeResult --> ObservePage: Next Step
    AnalyzeResult --> Finalize: Execution Complete

    Finalize --> [*]
```

### Design Principles

| Principle | Implementation |
|:---|:---|
| **Deterministic First** | Programmatic validation is preferred wherever possible. |
| **Bounded AI** | AI calls are restricted by configured budgets and execution limits. |
| **Grounded Planning** | Test cases reference actual discovered pages and elements. |
| **Human Control** | Sensitive actions require explicit approval. |
| **State Persistence** | Checkpoints support controlled pause and resume. |
| **Evidence First** | Defect analysis must reference actual execution evidence. |
| **Safe Termination** | Retry and execution limits prevent uncontrolled agent loops. |

---

## 🔄 Intelligent Self-Healing

When website elements change, traditional automation scripts can fail even when the application itself is functioning correctly.

Z-Test implements a three-level recovery mechanism.

```mermaid
flowchart TD
    A["Locator Failure"] --> B["Level 1: Deterministic Recovery"]

    B -->|Success| S["Resume Execution"]
    B -->|Failed| C["Level 2: Similarity-Based Recovery"]

    C -->|Confident Match| S
    C -->|Ambiguous Match| H["Human Review"]
    C -->|No Match| D["Level 3: Bounded AI Recovery"]

    D -->|Validated Recovery| S
    D -->|Ambiguous| H
    D -->|Failed| F["Automation Error"]

    H -->|Approved| S
    H -->|Rejected| F

    S --> V["Validate Original Assertion"]

    style A fill:#991B1B,color:#FFFFFF
    style B fill:#1E40AF,color:#FFFFFF
    style C fill:#4338CA,color:#FFFFFF
    style D fill:#6D28D9,color:#FFFFFF
    style H fill:#92400E,color:#FFFFFF
    style S fill:#166534,color:#FFFFFF
    style V fill:#0F766E,color:#FFFFFF
    style F fill:#991B1B,color:#FFFFFF
```

Self-healing never silently changes the original expected test outcome.

---

## 📊 Health & Insights

Z-Test provides deterministic quality insights based on actual execution results.

The workspace helps users understand:

- Functional application health.
- Passed and failed test cases.
- Blocked test cases.
- Automation errors.
- Defect severity and priority.
- Failed application workflows.
- Network and console failures.
- Self-healing activity.
- Areas requiring improvement.

> Automation failures and blocked preconditions are distinguished from genuine application defects to avoid misleading quality scores.

---

## 💬 Ask Z-Test

**Ask Z-Test** is an evidence-grounded conversational assistant that helps users understand their software testing results without manually inspecting every execution record.

### Example Questions

```text
Summarize the latest test execution.
```

```text
What is the overall application health?
```

```text
Which test cases failed and why?
```

```text
What are the critical areas that need improvement?
```

```text
Were any network errors detected?
```

```text
Show the evidence for the customer creation failure.
```

```text
Did the self-healing engine recover any failed locators?
```

```text
Which failures are application defects and which are automation errors?
```

```text
What should I prioritize before the next release?
```

The assistant retrieves persisted execution information and supporting evidence rather than inventing testing results.

---

## 🛠 Technology Stack

<div align="center">

### Frontend

<img src="https://skillicons.dev/icons?i=react,ts,vite,tailwind,html,css" />

### Backend

<img src="https://skillicons.dev/icons?i=python,fastapi,sqlite" />

### Development Tools

<img src="https://skillicons.dev/icons?i=git,github,vscode,npm" />

</div>

| Layer | Technologies |
|:---|:---|
| Frontend | React 19, TypeScript, Vite |
| Styling | Tailwind CSS, Lucide Icons |
| State & Data Fetching | TanStack Query, Axios |
| Routing | React Router |
| Backend | Python, FastAPI, Uvicorn |
| Agent Orchestration | LangGraph |
| LLM Integration | Groq, LangChain |
| Browser Automation | Playwright, Chromium |
| Database | SQLite, SQLAlchemy |
| Database Migrations | Alembic |
| Data Generation | Faker |
| Similarity Matching | RapidFuzz |
| Schema Validation | Pydantic |
| Report Generation | ReportLab |
| Automated Testing | Pytest, Pytest-Asyncio, HTTPX |
| Live Updates | Server-Sent Events and Polling |

---

## 📂 Project Structure

The following is a simplified overview of the project layout.

```text
Z-Test/
│
├── backend/
│   ├── scripts/
│   │   └── live_groq_smoke.py
│   ├── tests/
│   │   ├── test_product_browser.py
│   │   └── test_workspace.py
│   └── requirements.txt
│
├── frontend/
│   ├── src/
│   └── package.json
│
├── docs/
│   ├── DELIVERY.md
│   └── test-artifacts/
│
├── .env.example
├── start-backend.cmd
├── start-frontend.cmd
├── start-demo-site.cmd
├── start-demo-backend.cmd
└── README.md
```

For detailed architecture, API contracts, audit results, and limitations, refer to [Delivery Documentation](docs/DELIVERY.md).

---

## 🚀 Installation

### Prerequisites

| Requirement | Version |
|:---|:---|
| Python | 3.11+ |
| Node.js | 20+ |
| Operating System | Windows |
| Browser Engine | Chromium via Playwright |
| Groq API Key | Required for live AI planning |

> Docker, paid hosting, embedding models, and vector databases are not required.

### 1. Clone the Repository

```powershell
git clone https://github.com/dineshbalaks7/Z-Test.git
cd Z-Test
```

### 2. Create Python Virtual Environment

```powershell
py -m venv backend/.venv
```

### 3. Install Backend Dependencies

```powershell
backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
```

### 4. Install Playwright Chromium

```powershell
backend/.venv/Scripts/python.exe -m playwright install chromium
```

### 5. Configure Environment

```powershell
Copy-Item .env.example .env
```

Configure your Groq API key inside the `.env` file for live AI planning.

```env
GROQ_API_KEY=your_groq_api_key
```

The existing configured model is preserved.

> [!IMPORTANT]
> Never commit API keys, credentials, local databases, or sensitive browser artifacts to GitHub.

### 6. Install Frontend Dependencies

```powershell
cd frontend
npm.cmd ci
npm.cmd run build
cd ..
```

---

## ⚡ Quick Start

### Option A — Zero-Token Demonstration

Run the following commands in three separate terminals from the project root.

**Terminal 1 — Synthetic Demo Website**

```powershell
.\start-demo-site.cmd
```

**Terminal 2 — Demo Backend**

```powershell
.\start-demo-backend.cmd
```

**Terminal 3 — Frontend**

```powershell
.\start-frontend.cmd
```

### Application URLs

| Service | URL |
|:---|:---|
| 🌐 Frontend | http://127.0.0.1:5173 |
| ⚙️ Backend | http://127.0.0.1:8000 |
| 📚 Swagger API | http://127.0.0.1:8000/docs |
| 🧪 Demo Website | http://127.0.0.1:8765 |

> [!NOTE]
> The zero-token demo uses a scripted mock planning provider. Live RCA and healing model calls are disabled. Website discovery, browser actions, assertions, evidence collection, and deterministic RCA execute for real.
>
> This is a functional automation demonstration, not a live AI demonstration.

### Option B — Live AI Mode

Configure the Groq API key and authorised target origins in `.env`.

Start the backend:

```powershell
.\start-backend.cmd
```

Start the frontend in a separate terminal:

```powershell
.\start-frontend.cmd
```

Configure `BROWSER_ALLOWED_ORIGINS` or `ALLOWED_TARGET_DOMAINS` for authorised websites.

For local targets in development or testing:

```env
BROWSER_ALLOW_LOCALHOST=true
```

### Option C — Deterministic Mode

To generate discovery-derived test cases without AI planning:

```env
PLANNING_LLM_ENABLED=false
```

This mode avoids live planning model calls while retaining deterministic test generation.

---

## 🎬 Demo Walkthrough

### Step 1 — Register an Application

Open the frontend and select **New Test**.

Enter:

```text
Application Name: Z-Test Demo
Target URL: http://127.0.0.1:8765
```

Confirm that you are authorised to test the application.

### Step 2 — Enter Testing Requirements

```text
Verify navigation, customer creation must show Customer created
successfully, service health must show All systems operational,
Locator lab save preferences must show Saved successfully.
```

### Step 3 — Discover the Application

Z-Test discovers available pages, navigation paths, forms, and interactive elements.

Review the generated application map.

### Step 4 — Generate and Approve Test Cases

Review the generated:

- Test scenarios.
- Test data.
- Execution steps.
- Expected outcomes.
- Assertions.
- Risk classifications.

Approve the immutable test scope before execution.

### Step 5 — Demonstrate Self-Healing

Before starting execution, change a locator in the synthetic demo website.

```powershell
Invoke-WebRequest -Method Post http://127.0.0.1:8765/control/change-locator
```

Start execution and observe how the recovery engine handles the changed locator.

### Step 6 — Monitor Live Execution

Monitor browser execution events, test results, and action approval requests.

Approve expected actions and resume execution when required.

### Step 7 — Investigate Defects

Open **Bug Explorer** and **Health & Insights**.

The demo intentionally includes controlled failures such as:

- Customer creation failure.
- Service availability failure.
- HTTP 503 response.
- Potential minimum-length boundary validation failure.

Browser programmatic filling does not activate native minimum-length validation in every case.

### Step 8 — Ask Z-Test

Ask questions about the execution results.

```text
Why did the customer creation test fail?
```

```text
Show the network evidence for the service failure.
```

```text
What are the most important areas to fix?
```

Expand retrieved records to inspect supporting evidence.

### Step 9 — Retest

Open **Test History**, select failed cases, confirm the safe environment and preconditions, and prepare a linked retest.

Explicitly approve the exact retest scope.

Original execution results remain unchanged.

### Step 10 — Export Reports

Open **Reports** and download the results in:

- PDF format.
- JSON format.

A passing retest is one successful observation, not proof of a permanent fix.

---

## 🗄 Database Management

Z-Test uses SQLite for local persistence and Alembic for schema migrations.

Startup scripts automatically apply pending migrations.

To manage migrations manually:

```powershell
cd backend

.venv/Scripts/python.exe -m alembic current

.venv/Scripts/python.exe -m alembic upgrade head
```

Check schema consistency:

```powershell
.venv/Scripts/python.exe -m alembic check
```

The additive `f12a_workspace` migration follows Module 10 and introduces conversation and approval tables while preserving existing records.

> Back up important databases before performing manual migration operations.

---

## 🧪 Testing and Verification

<div align="center">

![Testing](https://img.shields.io/badge/Automated_Testing-Passing-22C55E?style=for-the-badge&logo=pytest)
![Build](https://img.shields.io/badge/Frontend_Build-Passing-22C55E?style=for-the-badge)
![Tokens](https://img.shields.io/badge/Offline_Test_Tokens-Zero-6366F1?style=for-the-badge)
![Browser](https://img.shields.io/badge/Chromium-E2E_Verified-0EA5E9?style=for-the-badge)

</div>

### Verification Coverage

| Verification | Status |
|:---|:---:|
| Backend Unit Tests | ✅ Passed |
| API Integration Tests | ✅ Passed |
| Browser Automation Tests | ✅ Passed |
| Website Discovery Tests | ✅ Passed |
| AI Planning Tests with Mocks | ✅ Passed |
| Self-Healing Tests | ✅ Passed |
| Evidence Collection Tests | ✅ Passed |
| Root Cause Analysis Tests | ✅ Passed |
| Security Validation Tests | ✅ Passed |
| React / Chromium E2E Tests | ✅ Passed |
| Frontend Production Build | ✅ Passed |
| Database Schema Validation | ✅ Passed |

### Run the Complete Test Suite

```powershell
cd frontend
npm.cmd run build

cd ../backend
.venv/Scripts/python.exe -m pytest -q
```

### Run Browser Integration Tests

```powershell
.venv/Scripts/python.exe -m pytest tests/test_product_browser.py -q
```

### Run Workspace Tests

```powershell
.venv/Scripts/python.exe -m pytest tests/test_workspace.py -q
```

The browser integration test starts isolated frontend, backend, and target servers, interacts with the actual React UI, and saves test artifacts.

```text
docs/test-artifacts/
```

Offline tests use mocked planning responses and consume no live Groq tokens.

### Test Count Note

The earlier README records 109 passing tests, while the project status report records 115 passing tests.

Run the current test suite to confirm the exact count for the checked-out repository version.

### Live Groq Smoke Test

A bounded live-provider smoke test is available at:

```text
backend/scripts/live_groq_smoke.py
```

After explicit authorisation, execute from the backend directory:

```powershell
.venv/Scripts/python.exe -m scripts.live_groq_smoke --allow-live
```

This test reports actual provider usage and does not start browser execution.

---

## 🔐 Security & Responsible AI

Security and human oversight are integrated into the testing lifecycle.

| Security Control | Purpose |
|:---|:---|
| Origin Allowlisting | Restricts testing to authorised targets. |
| SSRF Protection | Blocks unauthorised internal and sensitive network destinations. |
| Browser Isolation | Separates browser execution contexts. |
| Human Approval | Prevents uncontrolled execution of sensitive actions. |
| Credential Protection | Uses symbolic credential references instead of raw secrets in plans. |
| Evidence Redaction | Removes sensitive information from captured artifacts. |
| Prompt Injection Defense | Treats website content as untrusted data. |
| Execution Limits | Prevents uncontrolled execution and retry loops. |
| LLM Budget Controls | Restricts unnecessary model consumption. |
| Immutable Test Plans | Preserves approved execution scope. |
| Evidence Validation | Prevents unsupported defect claims. |

> [!WARNING]
> Z-Test is a trusted, single-user localhost prototype.
>
> Owner headers scope local data but do not provide production-grade multi-user authentication.
>
> Do not expose the application directly to the public internet.

---

## ⚙️ Troubleshooting

<details>
<summary><b>Python access denied</b></summary>

Recreate the virtual environment using an accessible Python installation. Windows Store Python installations may require additional permissions.

</details>

<details>
<summary><b>PowerShell blocks npm.ps1</b></summary>

Use:

```powershell
npm.cmd ci
npm.cmd run build
```

</details>

<details>
<summary><b>Chromium browser missing</b></summary>

From the backend directory:

```powershell
.venv/Scripts/python.exe -m playwright install chromium
```

</details>

<details>
<summary><b>Database tables missing</b></summary>

From the backend directory:

```powershell
.venv/Scripts/python.exe -m alembic upgrade head
```

Relative SQLite paths resolve from the current working directory.

</details>

<details>
<summary><b>Target website blocked</b></summary>

Verify:

- Browser origin allowlists.
- Authorised target domains.
- Localhost permissions.
- Private network restrictions.

Application registration does not bypass security controls.

</details>

<details>
<summary><b>CORS or network errors</b></summary>

The frontend API base URL defaults to:

```env
VITE_API_BASE_URL=http://127.0.0.1:8000/api/v1
```

Add the frontend origin to `CORS_ORIGINS`.

Rebuild the frontend after environment changes.

</details>

<details>
<summary><b>Groq API errors or rate limits</b></summary>

Check the configured API key and provider limits.

Use the explicit demo backend for zero-token scripted planning.

When AI planning is unavailable, new jobs can retain discovery-derived deterministic cases and display a limited-coverage warning.

For an already failed wizard step, select **Continue without AI** to create a new deterministic draft from the existing discovery and requirements.

Review and approval remain mandatory.

</details>

<details>
<summary><b>Execution awaiting approval</b></summary>

Review the displayed action, approve or reject it, and resume execution.

Cancellation remains available.

</details>

<details>
<summary><b>Missing evidence</b></summary>

Evidence artifacts may be optional, restricted, expired, or still finalising.

Missing optional evidence does not change execution outcomes.

</details>

<details>
<summary><b>Older executions are missing from selectors</b></summary>

The dashboard displays the latest 20 executions.

The existing execution API supports pagination.

</details>

---

## 🚧 Known Limitations

- The current application is designed for trusted single-user local operation.
- Production-grade multi-user authentication is not implemented.
- Backend execution credential support exists, but the frontend does not yet provide a dedicated credential input form before execution.
- The testing wizard uses bounded discovery defaults.
- Live AI capabilities depend on configured Groq access and provider limits.
- The zero-token demo uses scripted planning responses.
- Self-healing cannot guarantee recovery from every application change.
- Automated testing cannot guarantee complete application coverage.
- Human approval is required for sensitive actions and linked retesting.

---

## 🗺️ Future Roadmap

```mermaid
timeline
    title Z-Test Product Roadmap

    Phase 1 : Backend Foundation
            : Browser Automation
            : Website Discovery

    Phase 2 : AI Test Planning
            : LangGraph Orchestration
            : Test Execution

    Phase 3 : Test Data Generation
            : Self-Healing
            : Evidence Collection
            : Root Cause Analysis

    Phase 4 : Product Workspace
            : Health and Insights
            : Ask Z-Test
            : Reporting

    Future  : Automatic Bug Reproduction
            : Regression Intelligence
            : CI/CD Integration
            : Multi-User Authentication
            : Cross-Browser Testing
```

| Enhancement | Status |
|:---|:---:|
| Automatic Bug Reproduction | 🔜 Planned |
| Regression Intelligence | 🔜 Planned |
| CI/CD Pipeline Integration | 💡 Proposed |
| Multi-User Authentication | 💡 Proposed |
| Scheduled Test Execution | 💡 Proposed |
| Cross-Browser Testing | 💡 Proposed |
| Historical Quality Trends | 💡 Proposed |
| GitHub / Azure DevOps Integration | 💡 Proposed |
| Automatic Defect Ticket Creation | 💡 Proposed |

---

## 📚 Documentation

Detailed technical information is available in:

📄 [Project Delivery Documentation](docs/DELIVERY.md)

The documentation covers:

- Technical architecture.
- Implemented modules.
- API contracts.
- Security controls.
- Automated testing results.
- Known limitations.
- Recommended future enhancements.

---

## 💡 Why Z-Test?

| Traditional Testing | Z-Test |
|:---|:---|
| Manually written test scripts | Natural language and discovery-grounded test planning |
| Manual website exploration | Automated bounded application discovery |
| Fragile element locators | Multi-level self-healing |
| Repetitive manual execution | Stateful browser automation |
| Manual failure investigation | Evidence-grounded root cause analysis |
| Scattered screenshots and logs | Structured evidence collection |
| Manual quality assessment | Deterministic health insights |
| Static testing reports | Conversational analysis through Ask Z-Test |
| Uncontrolled retesting | Explicitly approved linked retesting |

---

<div align="center">

## 🚀 Built for the Future of Software Testing

<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=19&duration=3000&pause=1000&color=818CF8&center=true&vCenter=true&width=750&lines=Less+Manual+Testing.+More+Intelligence.;Automate+with+Confidence.;Analyze+with+Evidence.;Deliver+Better+Software." alt="Typing SVG" />

<br/>

**Z-Test — Autonomous AI Software Testing Platform**


<br/>

<a href="https://github.com/dineshbalaks7/Z-Test">
  <img src="https://img.shields.io/badge/View_GitHub_Repository-181717?style=for-the-badge&logo=github&logoColor=white" />
</a>

<br/><br/>

⭐ **If you find this project useful, consider starring the repository.**

<br/>

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:09090B,50:312E81,100:6366F1&height=120&section=footer" width="100%" />

</div>
