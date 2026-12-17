import type { LucideIcon } from "lucide-react";
import { Construction, Layers } from "lucide-react";

interface PlaceholderPageProps {
  title: string;
  description: string;
  plannedModule: string;
  plannedCapabilities: string[];
  icon: LucideIcon;
}

export function PlaceholderPage({
  title,
  description,
  plannedModule,
  plannedCapabilities,
  icon: Icon,
}: PlaceholderPageProps) {
  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-amber-500/30 bg-amber-950/20 p-5">
        <div className="flex flex-wrap items-start gap-4">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300">
            <Construction className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center rounded-full border border-amber-400/30 bg-amber-500/10 px-2.5 py-0.5 text-xs font-semibold uppercase tracking-wide text-amber-300">
                Placeholder — Not Yet Implemented
              </span>
              <span className="text-xs font-medium text-slate-400">{plannedModule}</span>
            </div>
            <h2 className="text-lg font-semibold text-slate-100">{title}</h2>
            <p className="text-sm text-slate-300">{description}</p>
          </div>
        </div>
      </div>

      <section
        aria-labelledby="planned-scope-heading"
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-6"
      >
        <div className="mb-4 flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-slate-700 bg-slate-800 text-indigo-300">
            <Icon className="h-4.5 w-4.5" aria-hidden="true" />
          </div>
          <div>
            <h3 id="planned-scope-heading" className="text-base font-semibold text-slate-100">
              Planned Capabilities
            </h3>
            <p className="text-xs text-slate-400">
              Module 1 establishes routing and layout shells without mock data or simulated results.
            </p>
          </div>
        </div>

        <ul className="space-y-2.5">
          {plannedCapabilities.map((capability) => (
            <li
              key={capability}
              className="flex items-start gap-2.5 rounded-lg border border-slate-800/90 bg-slate-950/60 px-3.5 py-2.5 text-sm text-slate-300"
            >
              <Layers className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" aria-hidden="true" />
              <span>{capability}</span>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

