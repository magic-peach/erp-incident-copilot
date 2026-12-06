"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { CategoryBadge } from "@/components/badges";
import { ErrorBox, Loading } from "@/components/states";
import { api, formatTime, type FixRecord } from "@/lib/api";

export default function FixLibraryPage() {
  const [fixes, setFixes] = useState<FixRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.fixes().then(setFixes, (e: Error) => setError(e.message));
  }, []);

  if (error) return <ErrorBox message={error} />;
  if (!fixes) return <Loading />;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Fix library</h1>
        <p className="mt-1 text-sm text-slate-500">
          Every approved fix, newest first. A fix that was rolled back stays as a negative example. With
          MEMORY on, the agent sees the most similar ones as citable records (memory:FIX-…), but every
          root-cause sentence must also cite current evidence.
        </p>
      </div>
      <div className="overflow-hidden rounded-xl bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-2">Fix</th>
              <th className="px-4 py-2">Ticket</th>
              <th className="px-4 py-2">Category</th>
              <th className="px-4 py-2">Object</th>
              <th className="px-4 py-2">Change</th>
              <th className="px-4 py-2">Approved</th>
              <th className="px-4 py-2">Outcome</th>
            </tr>
          </thead>
          <tbody>
            {fixes.map((f) => (
              <tr key={f.id} className="border-t border-slate-100 align-top">
                <td className="px-4 py-3 font-mono text-xs">{f.fix}</td>
                <td className="px-4 py-3">
                  <Link href={`/tickets/${f.ticket_id}`} className="font-mono text-xs text-indigo-700 hover:underline">
                    {f.ticket_id}
                  </Link>
                  <p className="text-xs text-slate-600">{f.ticket_title}</p>
                </td>
                <td className="px-4 py-3">
                  <CategoryBadge category={f.category} />
                </td>
                <td className="px-4 py-3 font-mono text-xs text-slate-700">{f.root_cause_object}</td>
                <td className="px-4 py-3 font-mono text-xs text-slate-600">{f.fix_type}</td>
                <td className="px-4 py-3 text-xs text-slate-600">{formatTime(f.approved_at)}</td>
                <td className="px-4 py-3 text-xs">
                  {f.rolled_back ? (
                    <span className="font-medium text-orange-700">Rolled back</span>
                  ) : (
                    <span className="text-emerald-700">In place</span>
                  )}
                </td>
              </tr>
            ))}
            {fixes.length === 0 && (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-sm text-slate-500">
                  No approved fixes yet. Approve one on a ticket page and it appears here.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
