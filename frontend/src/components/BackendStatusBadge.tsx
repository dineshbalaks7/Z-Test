import { AlertTriangle, CheckCircle2, RefreshCw, WifiOff } from "lucide-react";
import { useBackendHealth } from "../hooks/useBackendHealth";

export function BackendStatusBadge() {
  const { data, error, isLoading, isFetching, refetch } = useBackendHealth();

  if (isLoading) {
    return (
      <div
        className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700"
        role="status"
        aria-live="polite"
      >
        <RefreshCw className="h-3.5 w-3.5 animate-spin text-teal-600" aria-hidden="true" />
        <span>Checking backend…</span>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="inline-flex items-center gap-2">
        <div
          className="inline-flex items-center gap-2 rounded-full border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-800"
          role="status"
          aria-live="polite"
        >
          <WifiOff className="h-3.5 w-3.5 text-rose-600" aria-hidden="true" />
          <span>Backend Disconnected</span>
        </div>
        <button
          type="button"
          onClick={() => void refetch()}
          disabled={isFetching}
          aria-label="Retry backend health check"
          className="inline-flex items-center justify-center rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 transition hover:border-slate-300 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} aria-hidden="true" />
        </button>
      </div>
    );
  }

  const isHealthy = data.data.status === "healthy";

  return (
    <div className="inline-flex items-center gap-2">
      <div
        className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium ${
          isHealthy
            ? "border-emerald-200 bg-emerald-50 text-emerald-800"
            : "border-amber-200 bg-amber-50 text-amber-800"
        }`}
        role="status"
        aria-live="polite"
      >
        {isHealthy ? (
          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
        ) : (
          <AlertTriangle className="h-3.5 w-3.5 text-amber-600" aria-hidden="true" />
        )}
        <span>
          {isHealthy ? "Backend Connected" : "Backend Degraded"} · v{data.data.version}
        </span>
      </div>
      <button
        type="button"
        onClick={() => void refetch()}
        disabled={isFetching}
        aria-label="Refresh backend health status"
        className="inline-flex items-center justify-center rounded-lg border border-slate-200 bg-white p-1.5 text-slate-600 transition hover:border-slate-300 hover:bg-slate-100 hover:text-slate-900 disabled:opacity-50"
      >
        <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} aria-hidden="true" />
      </button>
    </div>
  );
}
