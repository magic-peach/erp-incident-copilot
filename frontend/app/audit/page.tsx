"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ErrorBox, Loading } from "@/components/states";
import { api, formatTime, type AuditEntry } from "@/lib/api";

const actionStyle: Record<string, string> = {
  apply: "text-emerald-700",
  rollback: "text-orange-700",
  "decision.approve": "text-emerald-700",
  "decision.reject": "text-slate-700",
  "apply.failed": "text-red-700",
  "investigate.failed": "text-red-700",
};

function summarize(e: AuditEntry): string {
  const d = e.detail;
  if (e.action === "tool_call") {
    const args = Object.entries((d.args as Record<string, unknown>) ?? {})
      .filter(([, v]) => v !== null && v !== undefined)
      .map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
      .join(", ");
    const n = Array.isArray(d.records) ? d.records.length : 0;
    return `${String(d.tool)}(${args}) → ${n} record${n === 1 ? "" : "s"}${d.note ? ` · ${String(d.note)}` : ""}`;
  }
  if (e.action === "investigate.done") {
    return `${String(d.category)} · ${String(d.object ?? "no object")} · confidence ${Number(d.confidence).toFixed(2)}${d.escalate ? " · escalated" : ""}`;
  }
  if (e.action === "apply" || e.action === "rollback") {
    const n = Array.isArray(d.diff) ? d.diff.length : 0;
    return `${n} row${n === 1 ? "" : "s"} changed in runtime landscape`;
  }
  if (typeof d.comment === "string") return d.comment || "(no comment)";
  if (typeof d.error === "string") return d.error;
  return JSON.stringify(d);
}

export default function AuditPage() {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.audit().then(setEntries, (e: Error) => setError(e.message));
  }, []);

  if (error) return <ErrorBox message={error} />;
  if (!entries) return <Loading />;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Audit log</h1>
        <p className="mt-1 text-sm text-slate-500">
          Append-only record of every investigation, tool call, decision, apply and rollback.
        </p>
      </div>
      <div className="overflow-hidden rounded-xl bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-3">Time</th>
              <th className="px-4 py-3">Actor</th>
              <th className="px-4 py-3">Action</th>
              <th className="px-4 py-3">Ticket</th>
              <th className="px-4 py-3">Detail</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {entries.map((e) => (
              <tr key={e.id} className="align-top">
                <td className="px-4 py-2.5 whitespace-nowrap text-slate-500">{formatTime(e.at)}</td>
                <td className="px-4 py-2.5 font-mono text-xs">{e.actor}</td>
                <td className={`px-4 py-2.5 font-mono text-xs ${actionStyle[e.action] ?? "text-slate-700"}`}>
                  {e.action}
                </td>
                <td className="px-4 py-2.5 font-mono text-xs">
                  {e.ticket_id ? (
                    <Link href={`/tickets/${e.ticket_id}`} className="text-indigo-700 hover:underline">
                      {e.ticket_id}
                    </Link>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="px-4 py-2.5 text-slate-700">
                  <span className="line-clamp-2 break-all font-mono text-xs">{summarize(e)}</span>
                </td>
              </tr>
            ))}
            {entries.length === 0 && (
              <tr>
                <td colSpan={5} className="px-4 py-10 text-center text-slate-500">
                  Nothing yet. Investigate a ticket to start the log.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
