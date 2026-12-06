"use client";

import { useEffect, useState } from "react";

import { ErrorBox, Loading } from "@/components/states";
import { api, type Outcomes } from "@/lib/api";

// Categorical slots 1-4 of the validated palette, in fixed order (see the dataviz notes in
// docs/ARCHITECTURE.md). Their contrast on white is below 3:1, so the table view below is required.
const SERIES = [
  { key: "approved", label: "Approved", color: "#257de0" },
  { key: "rejected", label: "Rejected", color: "#f47230" },
  { key: "escalated", label: "Escalated", color: "#00b894" },
  { key: "proposed", label: "Awaiting decision", color: "#f2a600" },
] as const;

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
      <p className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-900">{value}</p>
      {note && <p className="mt-1 text-xs text-slate-500">{note}</p>}
    </div>
  );
}

const pct = (v: number | null) => (v === null ? "n/a" : `${Math.round(v * 100)}%`);
const mins = (v: number | null) =>
  v === null ? "n/a" : v < 1 ? `${Math.round(v * 60)} s` : v < 90 ? `${v.toFixed(1)} min` : `${(v / 60).toFixed(1)} h`;

function DailyChart({ days }: { days: Outcomes["by_day"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const totals = days.map((d) => SERIES.reduce((n, s) => n + Number(d[s.key] ?? 0), 0));
  const max = Math.max(1, ...totals);
  const h = 160;
  return (
    <div>
      <div className="flex flex-wrap gap-4 text-xs text-slate-600" aria-label="Legend">
        {SERIES.map((s) => (
          <span key={s.key} className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      <div className="relative mt-4">
        <div className="flex items-end gap-[2px] border-b border-slate-300" style={{ height: h }}>
          {days.map((d, i) => (
            <div
              key={d.day}
              className="relative flex h-full flex-1 cursor-default flex-col-reverse"
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
            >
              {SERIES.map((s, j) => {
                const v = Number(d[s.key] ?? 0);
                if (!v) return null;
                const top = SERIES.slice(j + 1).every((t) => !Number(d[t.key] ?? 0));
                return (
                  <div
                    key={s.key}
                    style={{ height: (v / max) * (h - 4), background: s.color }}
                    className={`mx-auto w-full max-w-6 border-t-2 border-white first:border-t-0 ${top ? "rounded-t" : ""} ${hover !== null && hover !== i ? "opacity-50" : ""}`}
                  />
                );
              })}
            </div>
          ))}
        </div>
        {hover !== null && (
          <div
            className="pointer-events-none absolute -top-2 z-10 w-44 -translate-x-1/2 -translate-y-full rounded-lg bg-white p-3 text-xs shadow-lg ring-1 ring-slate-200"
            style={{ left: `${((hover + 0.5) / days.length) * 100}%` }}
          >
            <p className="font-medium text-slate-900">{days[hover].day}</p>
            {SERIES.map((s) => (
              <p key={s.key} className="mt-1 flex items-center gap-1.5 text-slate-600">
                <span className="inline-block h-2 w-2 rounded-sm" style={{ background: s.color }} />
                {s.label}
                <span className="ml-auto tabular-nums text-slate-900">{Number(days[hover][s.key] ?? 0)}</span>
              </p>
            ))}
          </div>
        )}
        <div className="mt-1 flex justify-between text-[11px] text-slate-500">
          <span>{days[0]?.day}</span>
          <span>{days[days.length - 1]?.day}</span>
        </div>
      </div>
    </div>
  );
}

function Breakdown({ title, counts }: { title: string; counts: Record<string, number> }) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0) || 1;
  return (
    <div className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">{title}</h2>
      <ul className="mt-3 space-y-2">
        {Object.entries(counts).map(([k, v]) => (
          <li key={k} className="text-sm">
            <div className="flex justify-between text-slate-700">
              <span>{k}</span>
              <span className="tabular-nums">{v}</span>
            </div>
            <div className="mt-1 h-1.5 rounded-full bg-slate-100">
              <div className="h-1.5 rounded-full bg-[#257de0]" style={{ width: `${(v / total) * 100}%` }} />
            </div>
          </li>
        ))}
        {Object.keys(counts).length === 0 && <li className="text-sm text-slate-500">Nothing yet.</li>}
      </ul>
    </div>
  );
}

export default function DashboardPage() {
  const [data, setData] = useState<Outcomes | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [table, setTable] = useState(false);

  useEffect(() => {
    api.outcomes().then(setData, (e: Error) => setError(e.message));
  }, []);

  if (error) return <ErrorBox message={error} />;
  if (!data) return <Loading />;
  const o = data.outcomes;

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Outcomes</h1>
          <p className="mt-1 text-sm text-slate-500">
            Built from the append-only audit log: every investigation, decision and rollback.
          </p>
        </div>
        <a
          href={api.outcomesCsvUrl}
          className="rounded-lg bg-white px-3 py-1.5 text-sm font-medium text-slate-700 ring-1 ring-slate-300 hover:bg-slate-50"
        >
          Export CSV
        </a>
      </div>

      {data.simulated > 0 && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span className="font-semibold">Simulated data.</span> {data.simulated} of {data.proposals} proposals were
          written by <code className="font-mono">make demo-seed</code> for this demo; they are not real results.{" "}
          <code className="font-mono">make reset</code> removes them.
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Tile label="Proposals" value={String(data.proposals)} note={`${o.escalated} escalated to a consultant`} />
        <Tile
          label="Approval rate"
          value={pct(data.approval_rate)}
          note={`${o.approved} approved, ${o.rejected} rejected`}
        />
        <Tile
          label="Rolled back"
          value={pct(data.rollback_rate)}
          note={`${data.rolled_back} of ${o.approved} approved fixes`}
        />
        <Tile
          label="Median time to proposal"
          value={mins(data.median_minutes_to_proposal)}
          note={`to decision: ${mins(data.median_minutes_to_decision)}`}
        />
      </div>

      <section className="rounded-xl bg-white p-6 ring-1 ring-slate-200">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Proposals per day, by outcome</h2>
          <button onClick={() => setTable(!table)} className="text-xs text-indigo-700 hover:underline">
            {table ? "Show chart" : "Show table"}
          </button>
        </div>
        <div className="mt-4">
          {data.by_day.length === 0 ? (
            <p className="text-sm text-slate-500">No investigations yet.</p>
          ) : table ? (
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="py-1">Day</th>
                  {SERIES.map((s) => (
                    <th key={s.key} className="py-1 text-right">
                      {s.label}
                    </th>
                  ))}
                  <th className="py-1 text-right">Rolled back</th>
                </tr>
              </thead>
              <tbody className="tabular-nums text-slate-700">
                {data.by_day.map((d) => (
                  <tr key={d.day} className="border-t border-slate-100">
                    <td className="py-1">{d.day}</td>
                    {SERIES.map((s) => (
                      <td key={s.key} className="py-1 text-right">
                        {Number(d[s.key] ?? 0)}
                      </td>
                    ))}
                    <td className="py-1 text-right">{Number(d.rolled_back ?? 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <DailyChart days={data.by_day} />
          )}
        </div>
      </section>

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Hours saved (estimate)</h2>
          <p className="mt-2 text-3xl font-semibold tabular-nums text-slate-900">{data.hours_saved_estimate} h</p>
          <p className="mt-2 text-xs text-amber-800">{data.estimate_note}</p>
          <dl className="mt-3 space-y-1 text-xs text-slate-600">
            {Object.entries(data.assumptions).map(([k, v]) => (
              <div key={k} className="flex justify-between">
                <dt>{k.replaceAll("_", " ")}</dt>
                <dd className="tabular-nums">{v}</dd>
              </div>
            ))}
          </dl>
        </section>
        <Breakdown title="By category" counts={data.by_category} />
        <Breakdown title="By source" counts={data.by_source} />
      </div>
    </div>
  );
}
