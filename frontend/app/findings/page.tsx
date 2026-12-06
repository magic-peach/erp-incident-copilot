"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { RiskBadge } from "@/components/badges";
import { ErrorBox, Loading } from "@/components/states";
import { api, type Finding } from "@/lib/api";

const RULES: Record<string, string> = {
  qas_drift: "QAS drift",
  conflicting_settings: "Conflicting settings",
  sod: "Segregation of duties",
  locked_job_user: "Job user locked or expired",
  inactive_partner: "Inactive partner in use",
  number_range: "Number range running out",
};

export default function FindingsPage() {
  const router = useRouter();
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    api.findings().then(setFindings, (e: Error) => setError(e.message));
  }, []);

  const createTicket = async (f: Finding) => {
    setBusy(f.id);
    try {
      const t = await api.ticketFromFinding(f.id);
      router.push(`/tickets/${t.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(null);
    }
  };

  if (error) return <ErrorBox message={error} />;
  if (!findings) return <Loading />;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Config audit</h1>
        <p className="mt-1 text-sm text-slate-500">
          {findings.length} findings in the runtime landscape, found without a ticket. Each cites the rows it
          rests on. A ticket made from a finding is investigated and approved like any other: nothing changes
          from this page.
        </p>
      </div>
      <ul className="space-y-3">
        {findings.map((f) => (
          <li key={f.id} className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <span className="font-mono">{f.id}</span>
              <RiskBadge level={f.severity} />
              <span>{RULES[f.rule] ?? f.rule}</span>
              <span className="font-mono">{f.object}</span>
              <span className="ml-auto">
                {f.ticket_id ? (
                  <Link href={`/tickets/${f.ticket_id}`} className="font-medium text-indigo-700 hover:underline">
                    Open {f.ticket_id}
                  </Link>
                ) : (
                  <button
                    onClick={() => createTicket(f)}
                    disabled={busy !== null}
                    className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                  >
                    {busy === f.id ? "Creating…" : "Create ticket"}
                  </button>
                )}
              </span>
            </div>
            <h2 className="mt-2 font-medium text-slate-900">{f.title}</h2>
            <p className="mt-1 text-sm text-slate-700">{f.detail}</p>
            <p className="mt-1 text-sm text-slate-600">
              <span className="font-medium">Impact:</span> {f.impact}
            </p>
            <div className="mt-2 flex flex-wrap gap-1">
              {f.citations.map((c) => (
                <span key={c} className="max-w-full break-all rounded bg-slate-50 px-1.5 py-0.5 font-mono text-[11px] text-slate-700 ring-1 ring-slate-200">
                  {c}
                </span>
              ))}
            </div>
            {f.fix && (
              <p className="mt-2 text-xs text-slate-500">
                Possible fix (passes the dry run, applied only through a ticket and an approval): {f.fix.description}
              </p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
