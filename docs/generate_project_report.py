from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "Z-Test-Complete-Project-Report.pdf"
styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name="Small", parent=styles["BodyText"], fontSize=8.5, leading=12, textColor=colors.HexColor("#475569")))

story = []

def text(value, style="BodyText"):
    story.extend([Paragraph(value, styles[style]), Spacer(1, 7)])

def table(rows, widths):
    data = [[Paragraph(str(cell), styles["Small"]) for cell in row] for row in rows]
    story.append(Table(data, colWidths=widths, repeatRows=1, style=TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dff5f1")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
    ])))
    story.append(Spacer(1, 8))

def footer(canvas, doc):
    canvas.setFillColor(colors.HexColor("#64748b"))
    canvas.drawString(18 * mm, 12 * mm, f"Z-Test Complete Project Report | Page {doc.page}")

story += [
    Paragraph("Z-Test", styles["Title"]),
    Paragraph("Complete Project Delivery Report", styles["Heading1"]),
    Spacer(1, 8 * mm),
    Paragraph("Local AI software testing workspace", styles["Heading2"]),
    Spacer(1, 5 * mm),
    Paragraph("Prepared: 17 December 2026", styles["Normal"]),
    Paragraph("Repository: https://github.com/dineshbalaks7/Z-Test", styles["Normal"]),
    Paragraph("Scope: implementation, architecture, verification, operations and known limitations", styles["Small"]),
    PageBreak(),
]

text("1. Executive Summary", "Heading1")
text("Z-Test is a local evidence-led testing workspace that discovers authorized web applications, converts requirements into structured test plans, executes browser tests, collects evidence, performs eligible locator healing, analyzes failures and produces health and reporting views. The implementation preserves FastAPI, React, TypeScript, Vite, Playwright, SQLite, React Router, TanStack Query, Axios and Lucide.")
table([
    ["Area", "Delivered state"],
    ["Backend", "FastAPI API and existing Modules 1-10 implementation"],
    ["Frontend", "React, TypeScript, Vite, Tailwind and existing TanStack/Axios integration"],
    ["Browser", "Real Playwright discovery and execution"],
    ["AI", "Optional Groq; deterministic fallback and scripted demo available"],
    ["Persistence", "SQLAlchemy/SQLite plus additive workspace migration"],
    ["Verification", "109 automated tests passed in the final delivery record"],
], [38 * mm, 118 * mm])

story.append(PageBreak())
text("2. Product Workflow", "Heading1")
text("Register an authorized application; provide requirements; discover the site; generate test cases; review and approve an immutable plan; execute browser tests; monitor progress; collect evidence; approve eligible healing; analyze failures; calculate health; investigate defects; ask Z-Test; prepare explicit retests; and download reports.")
table([
    ["Stage", "Implementation"],
    ["Application", "Target, base URL, environment and authorisation confirmation"],
    ["Requirements", "Natural-language scope and inline validation"],
    ["Discovery", "BFS crawl, page/workflow map, forms and coverage limitations"],
    ["Planning", "Cases, suites, priority, risk, steps, assertions and test data"],
    ["Approval", "Immutable approved plan versions"],
    ["Execution", "Playwright actions, outcomes and persisted event timeline"],
    ["Evidence", "Screenshots plus bounded redacted network/console records"],
    ["Healing", "Candidate validation and explicit approval where required"],
    ["RCA", "Rule/model defect analysis and competing hypotheses"],
    ["Reporting", "On-demand PDF and JSON reports"],
], [38 * mm, 118 * mm])

story.append(PageBreak())
text("3. Architecture", "Heading1")
text("Backend: FastAPI v1 routes -> validated requests -> services/repositories -> SQLAlchemy/SQLite.")
text("Frontend: React -> React Router -> TanStack Query -> Axios -> FastAPI API. Reusable shell, scope selectors, responsive pages and existing route paths are preserved.")
text("Execution: existing LangGraph and Playwright runtime -> assertions -> eligible healing -> evidence -> RCA -> health and reports. No second browser engine or external agent framework was added.")
text("Assistant: constrained intent classification routes to scoped database/repository operations. The model does not receive arbitrary SQL or code-execution capability.")
text("Database: migration f12a_workspace adds assistant conversations and workspace action approvals while preserving existing records.")

story.append(PageBreak())
text("4. Security and Governance", "Heading1")
for item in [
    "Target URL scheme, credential, private-network and metadata checks",
    "Explicit origin allowlists and authorised target-domain checks",
    "Isolated browser sessions and bounded concurrency",
    "High-risk action and locator recovery approval",
    "Redacted telemetry and restricted evidence handling",
    "Safe stored-artifact paths and retention limits",
    "LLM call, context, output and execution limits",
    "No backend secrets displayed in the frontend",
    "Trusted local single-user scope; owner headers are not production authentication",
    "No live Groq call was used during automated verification",
]: text("• " + item)

story.append(PageBreak())
text("5. Health and Coverage Model", "Heading1")
text("Observed health = passed evaluated tests divided by passed plus failed tests, rounded to two decimal places. A null result is displayed as Not Assessed when no evaluated outcomes exist.")
text("Evaluation coverage = evaluated tests divided by approved planned instances. Blocked, skipped, cancelled, automation error, inconclusive, pending and running outcomes are excluded from health and shown independently.")
text("Execution completion and evaluation coverage are separate metrics. Discovered website functionality coverage is not inferred from pass rate.")
table([
    ["Metric", "Behavior"],
    ["Health score", "Pass / (Pass + Fail), or Not Assessed"],
    ["Evaluation coverage", "Evaluated / planned approved instances"],
    ["Execution completion", "Completed test cases / total test cases"],
    ["Critical warning", "Independent from health score"],
    ["Discovered coverage", "Not claimed from execution pass rate"],
], [48 * mm, 108 * mm])

story.append(PageBreak())
text("6. Verification Summary", "Heading1")
text("Final delivery record: 109 tests passed, 0 failed, 52 warnings in 160.61 seconds. The targeted healing, product, migration and browser run passed 17 tests in 58.15 seconds.")
text("Verified browser workflow: registration, discovery, scripted planning, immutable approval, browser execution, deliberate failures, locator healing, health, investigation areas, Ask Z-Test evidence retrieval, PDF download, explicit retest approval and mobile navigation.")
text("Live Groq token consumption during automated verification: 0. Provider smoke testing requires separate explicit authorisation.")
text("Synthetic product test: 8 planned cases, 5 passed, 3 failed, 100 percent evaluation coverage and 62.5 percent health.")

for filename, title in [
    ("docs/test-artifacts/live-execution.png", "Live Execution Evidence"),
    ("docs/test-artifacts/health-insights.png", "Health and Insights Evidence"),
    ("docs/test-artifacts/assistant.png", "Ask Z-Test Evidence"),
    ("docs/test-artifacts/mobile-navigation.png", "Mobile Navigation Evidence"),
]:
    image_path = ROOT / filename
    if image_path.exists():
        story.append(PageBreak())
        text(title, "Heading1")
        story.append(Image(str(image_path), width=170 * mm, height=95 * mm, kind="proportional"))

story.append(PageBreak())
text("7. Reporting and Evidence", "Heading1")
text("PDF and JSON reports are generated on demand from recorded results and redacted evidence. Report data includes application and execution scope, health, evaluation coverage, exclusions, functionality scores, defect investigations and limitations.")
text("Evidence includes screenshots, assertion records, network/console references and stored artifact links where present. Optional evidence absence does not change original outcomes.")
text("The separate Z3 Connect execution PDF is docs/Z3-Connect-Execution-8c021456.pdf. It does not prove every navigation mismatch has a verified RCA defect draft unless a defect draft exists.")

story.append(PageBreak())
text("8. Retest and Approval", "Heading1")
text("Test History supports failed-test selection and safe-environment confirmation. The backend prepares a one-use approval containing application, immutable plan version, exact test IDs and state-change risk. Explicit confirmation launches a linked execution while preserving original results.")
text("A passing retest is one observation and is not proof of a permanent fix.")

story.append(PageBreak())
text("9. Known Limitations", "Heading1")
for item in [
    "Trusted single-user localhost prototype; owner headers are not enterprise authentication",
    "Latest 20 executions are exposed by dashboard selectors",
    "Full draft step/assertion editing remains limited to backend-supported operations",
    "Persistent encrypted credential-management UI is not implemented",
    "Dataset parameter-instance retest UI is not implemented",
    "Browser video is disabled and is not claimed",
    "Comprehensive security, accessibility and production-readiness certification is outside scope",
    "Discovered functionality coverage is not inferred from crawler pass rate",
    "Live Groq smoke testing was not run",
    "External sites may require CAPTCHA, MFA, cookies or additional authorization",
    "Third-party redirects and ads can limit discovery or navigation",
]: text("• " + item)

story.append(PageBreak())
text("10. Operations", "Heading1")
text("Windows demo startup: run start-demo-site.cmd, start-demo-backend.cmd and start-frontend.cmd. Open http://127.0.0.1:5173. The demo target runs at http://127.0.0.1:8765 and scripted planning avoids live Groq calls.")
text("Normal startup: configure the root .env, run start-backend.cmd and start-frontend.cmd. Set target origins explicitly and enable localhost only in development/testing.")
text("Database: upgrade migrations with Alembic. Secrets, SQLite databases, node modules, frontend build output and backend storage are excluded by .gitignore.")
text("Repository: https://github.com/dineshbalaks7/Z-Test")

story.append(PageBreak())
text("11. Final Assessment", "Heading1")
text("Z-Test is implemented as a complete local evidence-led testing workspace, not an architecture proposal. The core workflow is implemented and verified, including discovery, browser execution, assertions, evidence, deterministic health, conversations, approvals and reports.")
text("This report distinguishes verified functionality from limitations. AI behavior, external live-site behavior and security/accessibility certification remain bounded by configuration and must not be overstated.")

doc = SimpleDocTemplate(str(OUTPUT), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm, title="Z-Test Complete Project Report")
doc.build(story, onFirstPage=footer, onLaterPages=footer)
print(OUTPUT)
print(OUTPUT.stat().st_size)
