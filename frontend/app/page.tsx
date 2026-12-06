"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import {
  CategoryBadge,
  ConfidenceBadge,
  PriorityBadge,
  SourceBadge,
  StatusBadge,
} from "@/components/badges";
import { ErrorBox, Loading } from "@/components/states";
import { api, formatTime, type QueueItem } from "@/lib/api";

const FILTERS = ["all", "new", "proposed", "escalated", "applied"] as const;
type Filter = (typeof FILTERS)[number];

export default function QueuePage() {
  const [items, setItems] = useState<QueueItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");

  useEffect(() => {
    api.tickets().then(setItems, (e: Error) => setError(e.message));
  }, []);

  const shown = useMemo(
    () =>
      (items ?? []).filter((t) => {
        const status = t.proposal?.status ?? "new";
        return filter === "all" || status === filter;
      }),
    [items, filter],
  );

  if (error) return <ErrorBox message={error} />;
  if (!items) return <Loading />;

  return (
    <div className="space-y-5">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Ticket queue</h1>
          <p className="mt-1 text-sm text-slate-500">
            {items.length} L1/L2 tickets. Open one and run the agent to get a cited root cause and a
            proposed fix.
          </p>
        </div>
        <div className="flex gap-1 rounded-lg bg-white p-1 ring-1 ring-slate-200">
          {FILTERS.map((f) => (
            <button
              key={f}
              onClick={() => setFilter(f)}
              className={`rounded-md px-3 py-1 text-xs font-medium capitalize ${
                filter === f ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
              }`}
            >
              {f}
            </button>
          ))}
        </div>
      </div>

      <div className="overflow-hidden rounded-xl bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-3">Ticket</th>
              <th className="px-4 py-3">Priority</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3">Category</th>
              <th className="px-4 py-3">Confidence</th>
              <th className="px-4 py-3">System</th>
              <th className="px-4 py-3">Created</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {shown.map((t) => (
              <tr key={t.id} className="hover:bg-slate-50">
                <td className="px-4 py-3">
                  <Link href={`/tickets/${t.id}`} className="group block">
                    <span className="font-mono text-xs text-slate-500">{t.id}</span>{" "}
                    <SourceBadge source={t.source} />
                    <span className="block font-medium text-slate-900 group-hover:text-indigo-700">
                      {t.title}
                    </span>
                  </Link>
                </td>
                <td className="px-4 py-3">
                  <PriorityBadge priority={t.priority} />
                </td>
                <td className="px-4 py-3">
                  <StatusBadge status={t.proposal?.status ?? "new"} />
                </td>
                <td className="px-4 py-3">
                  {t.proposal ? <CategoryBadge category={t.proposal.category} /> : <Dash />}
                </td>
                <td className="px-4 py-3">
                  {t.proposal ? <ConfidenceBadge value={t.proposal.confidence} /> : <Dash />}
                </td>
                <td className="px-4 py-3 font-mono text-xs text-slate-600">{t.system}</td>
                <td className="px-4 py-3 whitespace-nowrap text-slate-500">
                  {formatTime(t.created_at)}
                </td>
              </tr>
            ))}
            {shown.length === 0 && (
              <tr>
                <td colSpan={7} className="px-4 py-10 text-center text-slate-500">
                  No tickets with this status.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Dash() {
  return <span className="text-slate-300">—</span>;
}
