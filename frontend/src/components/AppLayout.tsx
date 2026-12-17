import { Menu, ShieldCheck, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { NAV_ROUTES } from "../config/navigation";
import { BackendStatusBadge } from "./BackendStatusBadge";
import { useWorkspace } from "../pages/Workspace";

function SidebarNavigation({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <div className="workspace-sidebar flex h-full flex-col">
      <div className="flex items-center gap-3 border-b border-slate-200 px-4 py-4">
        <div className="workspace-brand-mark flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-slate-200 bg-slate-100 text-slate-800">
          <ShieldCheck className="h-5 w-5" aria-hidden="true" />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="truncate text-base font-bold tracking-tight text-slate-900">Z-Test</span>
            <span className="rounded border border-slate-200 bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-slate-700">
              LOCAL
            </span>
          </div>
          <p className="truncate text-xs text-slate-500">Autonomous AI QA</p>
        </div>
      </div>

      <nav
        aria-label="Primary navigation"
        className="flex-1 overflow-y-auto overscroll-contain px-3 py-4"
      >
        <ul className="space-y-1">
          {NAV_ROUTES.map((item) => {
            const Icon = item.icon;
            return (
              <li key={item.path}>
                <NavLink
                  to={item.path}
                  end={item.path === "/"}
                  onClick={onNavigate}
                  className={({ isActive }) =>
                    `group flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-sm font-medium transition ${
                      isActive
                        ? "border border-slate-200 bg-slate-100 text-slate-900"
                        : "border border-transparent text-slate-600 hover:bg-slate-100/80 hover:text-slate-900"
                    }`
                  }
                >
                  {({ isActive }) => (
                    <span className="flex min-w-0 items-center gap-2.5">
                      <Icon
                        className={`h-4 w-4 shrink-0 ${isActive ? "text-[#b4542a]" : "text-slate-500"}`}
                        aria-hidden="true"
                      />
                      <span className="truncate">{item.label}</span>
                    </span>
                  )}
                </NavLink>
              </li>
            );
          })}
        </ul>
      </nav>

      <div className="border-t border-slate-200 px-4 py-3 text-xs text-slate-500">
        <p className="font-medium text-slate-700">Evidence-led testing</p>
        <p className="mt-0.5 text-[11px] text-slate-500">
          Bounded execution. Human approval.
        </p>
      </div>
    </div>
  );
}

export function AppLayout() {
  const location = useLocation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const { dashboard, dashboardError, appId, executionId, selectApp, selectExecution } = useWorkspace();
  const runs = dashboard?.executions.filter((run) => run.application_id === appId) ?? [];

  const currentRoute =
    NAV_ROUTES.find((route) =>
      route.path === "/" ? location.pathname === "/" : location.pathname.startsWith(route.path),
    ) ?? NAV_ROUTES[0];

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog?.open) {
      dialog.close();
    }
  }, [location.pathname]);

  const openMobileDrawer = () => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
  };

  const closeMobileDrawer = () => {
    const dialog = dialogRef.current;
    if (dialog?.open) {
      dialog.close();
    }
  };

  return (
    <div className="flex min-h-dvh bg-[#f6f7f9] text-[#17191d]">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      {/* Desktop persistent sidebar */}
      <aside className="hidden w-64 shrink-0 border-r border-slate-200 bg-white lg:block">
        <div className="sticky top-0 h-dvh">
          <SidebarNavigation />
        </div>
      </aside>

      {/* Mobile modal navigation drawer using native <dialog> */}
      <dialog
        ref={dialogRef}
        aria-label="Mobile navigation"
        className="mobile-nav-dialog lg:hidden"
        onClick={(event) => {
          if (event.target === dialogRef.current) {
            closeMobileDrawer();
          }
        }}
      >
        <div className="flex h-full w-72 max-w-[85dvw] flex-col border-r border-slate-200 bg-white text-slate-900 shadow-2xl">
          <div className="flex items-center justify-end border-b border-slate-200 px-3 py-2">
            <button
              type="button"
              onClick={closeMobileDrawer}
              aria-label="Close navigation menu"
              className="inline-flex items-center justify-center rounded-lg border border-transparent p-2 text-slate-600 hover:bg-slate-100 hover:text-slate-900"
            >
              <X className="h-5 w-5" aria-hidden="true" />
            </button>
          </div>
          <div className="min-h-0 flex-1">
            <SidebarNavigation onNavigate={closeMobileDrawer} />
          </div>
        </div>
      </dialog>

      {/* Main application column */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="workspace-toolbar sticky top-0 z-20">
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
            <div className="flex min-w-0 items-center gap-3">
              <button
                type="button"
                onClick={openMobileDrawer}
                aria-label="Open navigation menu"
                className="inline-flex items-center justify-center rounded-lg border border-slate-200 bg-white p-2 text-slate-700 hover:border-slate-300 hover:bg-slate-100 hover:text-slate-900 lg:hidden"
              >
                <Menu className="h-5 w-5" aria-hidden="true" />
              </button>
              <div className="min-w-0">
                <h1 id="main-content" tabIndex={-1} className="truncate text-lg font-semibold text-[#17191d]">
                  {currentRoute.label}
                </h1>
                <p className="truncate text-xs text-slate-500">{currentRoute.shortDescription}</p>
              </div>
            </div>

            <div className="toolbar-context">
              <label className="shell-selector">
                <span>Application</span>
                <select aria-label="Selected application" value={appId} onChange={(event) => selectApp(event.target.value)}>
                  <option value="">Select application</option>
                  {dashboard?.applications.map((application) => (
                    <option key={application.id} value={application.id}>{application.name}</option>
                  ))}
                </select>
              </label>
              <label className="shell-selector">
                <span>Execution</span>
                <select aria-label="Selected execution" value={executionId} onChange={(event) => selectExecution(event.target.value)}>
                  <option value="">No execution selected</option>
                  {runs.map((run) => (
                    <option key={run.id} value={run.id}>{run.id.slice(0, 8)} · {run.status}</option>
                  ))}
                </select>
              </label>
              <BackendStatusBadge />
            </div>
          </div>
        </header>

        <main className="min-w-0 flex-1 px-4 py-6 sm:px-6">
          <div className="mx-auto max-w-6xl">
            {Boolean(dashboardError) && (
              <div role="alert" className="notice error">
                {dashboardError instanceof Error ? dashboardError.message : String(dashboardError)}
              </div>
            )}
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
