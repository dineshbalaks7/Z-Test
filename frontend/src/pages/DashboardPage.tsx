import {
  AlertCircle,
  CheckCircle2,
  Database,
  FolderOpen,
  RefreshCw,
  Server,
  Shield,
} from "lucide-react";
import { Link } from "react-router-dom";
import { API_BASE_URL } from "../api/client";
import { NAV_ROUTES } from "../config/navigation";
import { useBackendHealth } from "../hooks/useBackendHealth";

export function DashboardPage() {
  const { data, error, isLoading, isFetching, refetch } = useBackendHealth();
  const health = data?.data;

  return (
    <div className="space-y-6">
      {/* Live Backend Connectivity Banner */}
      <section
        aria-labelledby="backend-status-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-6"
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Server className="h-5 w-5 text-indigo-400" aria-hidden="true" />
              <h2 id="backend-status-heading" className="text-base font-semibold text-white">
                Backend API Connection
              </h2>
            </div>
            <p className="text-sm text-slate-400">
              Live readiness check against{" "}
              <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-indigo-200">
                {API_BASE_URL}/health
              </code>
            </p>
          </div>

          <button
            type="button"
            onClick={() => void refetch()}
            disabled={isFetching}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:border-slate-500 hover:bg-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} aria-hidden="true" />
            <span>{isFetching ? "Refreshingâ€¦" : "Refresh Status"}</span>
          </button>
        </div>

        {isLoading && (
          <div className="mt-5 rounded-lg border border-slate-800 bg-slate-950/60 p-4 text-sm text-slate-300">
            Connecting to FastAPI backendâ€¦
          </div>
        )}

        {error && !health && (
          <div
            role="alert"
            className="mt-5 flex items-start gap-3 rounded-lg border border-rose-500/40 bg-rose-950/40 p-4 text-sm text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-rose-400" aria-hidden="true" />
            <div className="space-y-1">
              <p className="font-semibold">Unable to reach backend service</p>
              <p className="text-xs text-rose-200/90">
                [{error.code}] {error.message}
              </p>
            </div>
          </div>
        )}

        {health && (
          <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
              <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                API Status
              </p>
              <div className="mt-2 flex items-center gap-2">
                <CheckCircle2
                  className={`h-4 w-4 ${
                    health.status === "healthy" ? "text-emerald-400" : "text-amber-400"
                  }`}
                  aria-hidden="true"
                />
                <span className="text-sm font-semibold capitalize text-white">
                  {health.status}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">
                {health.app_name} Â· v{health.version} ({health.environment})
              </p>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
              <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Database
              </p>
              <div className="mt-2 flex items-center gap-2">
                <Database
                  className={`h-4 w-4 ${
                    health.checks.database.status === "ok" ? "text-emerald-400" : "text-rose-400"
                  }`}
                  aria-hidden="true"
                />
                <span className="text-sm font-semibold uppercase text-white">
                  {health.checks.database.status}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">
                Dialect: {health.checks.database.dialect}
              </p>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
              <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Artifact Storage
              </p>
              <div className="mt-2 flex items-center gap-2">
                <FolderOpen
                  className={`h-4 w-4 ${
                    health.checks.storage.status === "ok" ? "text-emerald-400" : "text-rose-400"
                  }`}
                  aria-hidden="true"
                />
                <span className="text-sm font-semibold uppercase text-white">
                  {health.checks.storage.status}
                </span>
              </div>
              <p className="mt-1 truncate text-xs text-slate-400">
                {health.checks.storage.directories.join(", ") || "None"}
              </p>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
              <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                Request Correlation
              </p>
              <div className="mt-2 flex items-center gap-2">
                <Shield className="h-4 w-4 text-indigo-400" aria-hidden="true" />
                <span className="truncate font-mono text-xs text-slate-200">
                  {data?.requestId ?? "N/A"}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">
                Checked {new Date(health.timestamp).toLocaleTimeString()}
              </p>
            </div>
          </div>
        )}
      </section>

      {/* Honest Module 1 Scope Summary */}
      <section
        aria-labelledby="module-status-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-6"
      >
        <div className="mb-4">
          <h2 id="module-status-heading" className="text-base font-semibold text-white">
            Module 1 Foundation Overview
          </h2>
          <p className="mt-1 text-sm text-slate-400">
            Autonomous discovery, browser execution, AI test generation, and reporting are not
            implemented yet. Unimplemented workspaces below are marked as placeholders.
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {NAV_ROUTES.filter((route) => route.path !== "/").map((route) => {
            const Icon = route.icon;
            return (
              <Link
                key={route.path}
                to={route.path}
                className="group flex flex-col justify-between rounded-lg border border-slate-800 bg-slate-950/60 p-4 transition hover:border-indigo-500/50 hover:bg-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <Icon className="h-4 w-4 text-indigo-400" aria-hidden="true" />
                    <span className="text-sm font-semibold text-slate-100 group-hover:text-white">
                      {route.label}
                    </span>
                  </div>
                  <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-400">
                    Placeholder
                  </span>
                </div>
                <p className="mt-2 text-xs text-slate-400">{route.shortDescription}</p>
                <p className="mt-3 text-[11px] font-medium text-slate-500">{route.shortDescription}</p>
              </Link>
            );
          })}
        </div>
      </section>
    </div>
  );
}


