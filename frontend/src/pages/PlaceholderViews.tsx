import {
  Activity,
  AppWindow,
  Bug,
  ClipboardList,
  FileBarChart2,
  GitCompareArrows,
  MessageSquareCode,
  PlusCircle,
  Settings,
} from "lucide-react";
import { PlaceholderPage } from "../components/PlaceholderPage";

export function ApplicationsPage() {
  return (
    <PlaceholderPage
      title="Applications"
      description="Register target web applications, configure allowed URLs, and manage autonomous site discovery snapshots."
      plannedModule="Module 2 — Application Registry & Discovery"
      icon={AppWindow}
      plannedCapabilities={[
        "Register web applications with base URLs and authorised target domain policies.",
        "Run autonomous sitemap, route, and interactive element discovery.",
        "Store application metadata, environment profiles, and encrypted test credentials.",
      ]}
    />
  );
}

export function NewTestPage() {
  return (
    <PlaceholderPage
      title="New Test"
      description="Author natural language testing requirements and launch bounded autonomous test runs."
      plannedModule="Module 3 — AI Test Planning"
      icon={PlusCircle}
      plannedCapabilities={[
        "Accept a target application URL and plain-English testing instructions.",
        "Generate structured test cases and intelligent test data using LangGraph + Groq.",
        "Enforce max step, retry, and LLM call limits before execution starts.",
      ]}
    />
  );
}

export function TestPlansPage() {
  return (
    <PlaceholderPage
      title="Test Plans"
      description="Inspect, organise, and review AI-generated test plans and step-by-step assertions."
      plannedModule="Module 3 — AI Test Planning"
      icon={ClipboardList}
      plannedCapabilities={[
        "Browse generated test suites, preconditions, and expected outcomes.",
        "Review and refine AI-synthesised test cases prior to browser execution.",
        "Track test coverage across discovered application workflows.",
      ]}
    />
  );
}

export function LiveExecutionPage() {
  return (
    <PlaceholderPage
      title="Live Execution"
      description="Monitor autonomous Playwright browser actions, self-healing locator decisions, and captured evidence."
      plannedModule="Module 4 — Autonomous Browser Execution"
      icon={Activity}
      plannedCapabilities={[
        "Stream step-by-step Playwright execution progress and action logs.",
        "Capture screenshots, browser console logs, network requests, traces, and recordings.",
        "Inspect self-healing selector recovery attempts within bounded retry limits.",
      ]}
    />
  );
}

export function BugExplorerPage() {
  return (
    <PlaceholderPage
      title="Bug Explorer"
      description="Review detected defects, attached evidence bundles, AI root cause analysis, and automatic reproduction steps."
      plannedModule="Module 5 — Defect Detection & Root Cause Analysis"
      icon={Bug}
      plannedCapabilities={[
        "Triage failures with correlated screenshots, console errors, and network traces.",
        "View AI-assisted root cause hypotheses and severity classifications.",
        "Trigger deterministic bug reproduction workflows.",
      ]}
    />
  );
}

export function RegressionTestingPage() {
  return (
    <PlaceholderPage
      title="Regression Testing"
      description="Compare historical test memory baselines against recent executions to detect behavioural regressions."
      plannedModule="Module 6 — Test Memory & Regression"
      icon={GitCompareArrows}
      plannedCapabilities={[
        "Persist repeatable test baselines in SQLite test memory.",
        "Execute targeted regression suites after target application updates.",
        "Highlight newly failing assertions and changed DOM/network behaviours.",
      ]}
    />
  );
}

export function AskZTestPage() {
  return (
    <PlaceholderPage
      title="Ask Z-Test"
      description="Conversational AI testing assistant grounded in your stored test runs, logs, and defect evidence."
      plannedModule="Module 7 — Ask Z-Test Assistant"
      icon={MessageSquareCode}
      plannedCapabilities={[
        "Ask natural language questions about failed runs, flaky flows, and bug evidence.",
        "Summarise execution traces and propose targeted follow-up tests.",
        "Operate strictly within configured LLM call budgets.",
      ]}
    />
  );
}

export function ReportsPage() {
  return (
    <PlaceholderPage
      title="Reports"
      description="View application health scores and export automated PDF and structured testing reports."
      plannedModule="Module 8 — Reporting & Health Scoring"
      icon={FileBarChart2}
      plannedCapabilities={[
        "Compute objective application health scores from verified test outcomes.",
        "Generate downloadable PDF reports via ReportLab.",
        "Archive generated report artifacts inside the configured storage/reports directory.",
      ]}
    />
  );
}

export function SettingsPage() {
  return (
    <PlaceholderPage
      title="Settings"
      description="Inspect runtime configuration, authorised target restrictions, credential protection, and execution bounds."
      plannedModule="Module 2+ — Security & Platform Controls"
      icon={Settings}
      plannedCapabilities={[
        "Manage authorised target domains and private-network restriction policies.",
        "Configure browser headless/timeout settings and agent step/LLM call bounds.",
        "Verify environment readiness without exposing raw API keys or credentials.",
      ]}
    />
  );
}

