"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { CategoryBadge, ConfidenceBadge, PriorityBadge, StatusBadge } from "@/components/badges";
import { DiffView } from "@/components/diff-view";
import { CitedText, EvidenceChip, EvidenceDrawer } from "@/components/evidence";
import { ErrorBox, Loading } from "@/components/states";
import {
  api,
  formatTime,
  type EvidenceRecord,
  type Proposal,
  type SimilarFix,
  type Ticket,
} from "@/lib/api";

export default function TicketPage() {
  const { id } = useParams<{ id: string }>();
  const [ticket, setTicket] = useState<(Ticket & { proposal_ids: number[] }) | null>(null);
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .ticket(id)
      .then(async (t) => {
        const latest = t.proposal_ids.length > 0 ? await api.proposal(t.proposal_ids[0]) : null;
        if (!cancelled) {
          setTicket(t);
          setProposal(latest);
        }
      })
      .catch((e: Error) => !cancelled && setError(e.message));
    return () => {
      cancelled = true;
    };
  }, [id]);

  const run = async (label: string, action: () => Promise<Proposal>) => {
    setBusy(label);
    setError(null);
    try {
      setProposal(await action());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (!ticket) return error ? <ErrorBox message={error} /> : <Loading />;

  return (
    <div className="space-y-6">
      <Link href="/" className="text-sm text-slate-500 hover:text-slate-900">
        ← Ticket queue
      </Link>

      <section className="rounded-xl bg-white p-6 ring-1 ring-slate-200">
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <span className="font-mono">{ticket.id}</span>
          <PriorityBadge priority={ticket.priority} />
          <span className="font-mono">{ticket.system}</span>
          <span>·</span>
          <span>
            {ticket.reported_by}, {formatTime(ticket.created_at)}
          </span>
          <span className="ml-auto">
            <StatusBadge status={proposal?.status ?? "new"} />
          </span>
        </div>
        <h1 className="mt-3 text-xl font-semibold tracking-tight">{ticket.title}</h1>
        <p className="mt-2 max-w-3xl leading-7 text-slate-700">{ticket.description}</p>
        <div className="mt-5">
          <button
            onClick={() => run("investigate", () => api.investigate(ticket.id))}
            disabled={busy !== null}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
          >
            {busy === "investigate"
              ? "Investigating…"
              : proposal
                ? "Investigate again"
                : "Run investigation"}
          </button>
        </div>
      </section>

      {error && <ErrorBox message={error} />}
      {proposal && <ProposalView proposal={proposal} busy={busy} run={run} />}
    </div>
  );
}

function ProposalView({
  proposal,
  busy,
  run,
}: {
  proposal: Proposal;
  busy: string | null;
  run: (label: string, action: () => Promise<Proposal>) => Promise<void>;
}) {
  const d = proposal.investigation.diagnosis;
  const pool = useMemo(() => {
    const out: Record<string, EvidenceRecord> = {};
    for (const t of proposal.investigation.tool_results) for (const r of t.records) out[r.id] = r;
    return out;
  }, [proposal]);
  const [openId, setOpenId] = useState<string | null>(null);

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-6 lg:col-span-2">
        <section className="rounded-xl bg-white p-6 ring-1 ring-slate-200">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Root cause</h2>
            <CategoryBadge category={d.root_cause_category} />
            <span className="ml-auto flex items-center gap-2 text-xs text-slate-500">
              Confidence <ConfidenceBadge value={d.confidence} />
            </span>
          </div>
          <div className="mt-4">
            <CitedText text={d.root_cause} pool={pool} onOpen={setOpenId} />
          </div>
          {d.root_cause_object && (
            <p className="mt-3 text-sm text-slate-500">
              Object: <span className="font-mono text-slate-800">{d.root_cause_object}</span>
            </p>
          )}
          {d.evidence.length > 0 && (
            <div className="mt-5 border-t border-slate-100 pt-4">
              <h3 className="text-xs font-medium uppercase tracking-wide text-slate-500">Cited evidence</h3>
              <ul className="mt-2 space-y-1.5">
                {d.evidence.map((e) => (
                  <li key={e.id} className="flex flex-wrap items-baseline gap-2 text-sm">
                    <EvidenceChip id={e.id} known={e.id in pool} onOpen={setOpenId} />
                    <span className="text-slate-600">{e.why}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>

        {d.escalate ? (
          <section className="rounded-xl bg-orange-50 p-6 ring-1 ring-orange-200">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-orange-800">
              Escalated to L2 consultant
            </h2>
            <p className="mt-1 text-sm text-orange-800">
              The agent did not find a cause it can stand behind, so it proposes no fix. Handover summary:
            </p>
            <pre className="mt-4 whitespace-pre-wrap rounded-lg bg-white p-4 font-sans text-sm leading-6 text-slate-800 ring-1 ring-orange-200">
              {d.escalation_reason}
            </pre>
          </section>
        ) : (
          <FixSection proposal={proposal} busy={busy} run={run} />
        )}
      </div>

      <div className="space-y-6">
        <TraceSection proposal={proposal} onOpen={setOpenId} />
        {!d.escalate && <SimilarFixes proposalId={proposal.id} />}
      </div>

      <EvidenceDrawer id={openId} record={openId ? pool[openId] : undefined} onClose={() => setOpenId(null)} />
    </div>
  );
}

function FixSection({
  proposal,
  busy,
  run,
}: {
  proposal: Proposal;
  busy: string | null;
  run: (label: string, action: () => Promise<Proposal>) => Promise<void>;
}) {
  const fix = proposal.investigation.diagnosis.proposed_fix;
  const [comment, setComment] = useState("");
  const [actor, setActor] = useState("consultant");
  const app = proposal.application;
  const diffs = app?.diff ?? proposal.plan?.diffs ?? [];

  return (
    <section className="rounded-xl bg-white p-6 ring-1 ring-slate-200">
      <div className="flex items-center gap-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Proposed fix</h2>
        {fix && <span className="font-mono text-xs text-slate-500">{fix.type}</span>}
      </div>
      {fix && <p className="mt-2 text-slate-800">{fix.description}</p>}
      {proposal.plan_error && (
        <p className="mt-3 text-sm text-red-700">This change set does not apply: {proposal.plan_error}</p>
      )}
      {diffs.length > 0 && (
        <div className="mt-4">
          <DiffView diffs={diffs} />
        </div>
      )}

      {proposal.status === "proposed" && (
        <div className="mt-6 space-y-3 border-t border-slate-100 pt-5">
          <p className="text-sm text-slate-600">
            Nothing changes until you approve. Approving applies this change set to the runtime copy of the
            landscape and records a rollback plan.
          </p>
          <textarea
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder="Comment (why you approve or reject)"
            rows={2}
            className="w-full rounded-lg border-0 px-3 py-2 text-sm ring-1 ring-slate-300 focus:ring-2 focus:ring-indigo-500"
          />
          <div className="flex flex-wrap items-center gap-3">
            <label className="text-sm text-slate-600">
              As{" "}
              <input
                value={actor}
                onChange={(e) => setActor(e.target.value)}
                className="ml-1 w-36 rounded-md border-0 px-2 py-1 text-sm ring-1 ring-slate-300"
              />
            </label>
            <button
              onClick={() => run("approve", () => api.decide(proposal.id, "approve", comment, actor))}
              disabled={busy !== null}
              className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {busy === "approve" ? "Applying…" : "Approve and apply"}
            </button>
            <button
              onClick={() => run("reject", () => api.decide(proposal.id, "reject", comment, actor))}
              disabled={busy !== null}
              className="rounded-lg bg-white px-4 py-2 text-sm font-medium text-slate-700 ring-1 ring-slate-300 hover:bg-slate-50 disabled:opacity-50"
            >
              Reject
            </button>
          </div>
        </div>
      )}

      {proposal.decision && (
        <p className="mt-5 border-t border-slate-100 pt-4 text-sm text-slate-600">
          {proposal.decision.decision === "approve" ? "Approved" : "Rejected"} by{" "}
          <span className="font-medium text-slate-900">{proposal.decision.actor}</span> on{" "}
          {formatTime(proposal.decision.at)}
          {proposal.decision.comment && <>: &ldquo;{proposal.decision.comment}&rdquo;</>}
        </p>
      )}

      {app && (
        <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
          {app.rolled_back_at ? (
            <span className="text-slate-600">
              Rolled back by {app.rolled_back_by} on {formatTime(app.rolled_back_at)}.
            </span>
          ) : (
            <>
              <span className="text-emerald-700">
                Applied to the runtime landscape on {formatTime(app.applied_at)}.
              </span>
              <button
                onClick={() => run("rollback", () => api.rollback(proposal.id, actor))}
                disabled={busy !== null}
                className="rounded-lg bg-white px-3 py-1.5 text-sm font-medium text-orange-700 ring-1 ring-orange-300 hover:bg-orange-50 disabled:opacity-50"
              >
                {busy === "rollback" ? "Rolling back…" : "Roll back"}
              </button>
            </>
          )}
        </div>
      )}
    </section>
  );
}

function TraceSection({ proposal, onOpen }: { proposal: Proposal; onOpen: (id: string) => void }) {
  const inv = proposal.investigation;
  return (
    <section className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Investigation</h2>
      <ol className="mt-3 space-y-3">
        {inv.tool_results.map((t, i) => (
          <li key={i} className="text-sm">
            <p className="font-mono text-xs text-slate-900">
              {i + 1}. {t.tool}
            </p>
            <p className="break-all font-mono text-[11px] text-slate-500">{JSON.stringify(t.args)}</p>
            {t.note && <p className="text-xs text-amber-700">{t.note}</p>}
            {t.records.length > 0 && (
              <details className="mt-1">
                <summary className="cursor-pointer text-xs text-slate-500">
                  {t.records.length} record{t.records.length === 1 ? "" : "s"}
                </summary>
                <div className="mt-1 flex flex-wrap gap-1">
                  {t.records.map((r) => (
                    <EvidenceChip key={r.id} id={r.id} known onOpen={onOpen} />
                  ))}
                </div>
              </details>
            )}
          </li>
        ))}
        {inv.tool_results.length === 0 && <li className="text-sm text-slate-500">No tools were called.</li>}
      </ol>
      <div className="mt-4 border-t border-slate-100 pt-3">
        <h3 className="text-xs font-medium uppercase tracking-wide text-slate-500">Model calls</h3>
        <ul className="mt-2 space-y-1 font-mono text-[11px] text-slate-600">
          {inv.llm_calls.map((c, i) => (
            <li key={i}>
              {c.purpose}: {c.provider}/{c.backend} {c.model} · {Math.round(c.latency_ms)} ms
              {c.failovers > 0 && ` · ${c.failovers} failover${c.failovers === 1 ? "" : "s"}`}
            </li>
          ))}
        </ul>
      </div>
      {inv.validation_errors.length > 0 && (
        <div className="mt-4 border-t border-slate-100 pt-3">
          <h3 className="text-xs font-medium uppercase tracking-wide text-red-700">Rejected outputs</h3>
          <ul className="mt-2 space-y-1 text-xs text-red-700">
            {inv.validation_errors.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function SimilarFixes({ proposalId }: { proposalId: number }) {
  const [fixes, setFixes] = useState<SimilarFix[] | null>(null);
  useEffect(() => {
    api.similar(proposalId).then(setFixes, () => setFixes([]));
  }, [proposalId]);
  if (!fixes || fixes.length === 0) return null;
  return (
    <section className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Similar approved fixes</h2>
      <ul className="mt-3 space-y-3">
        {fixes.map((f) => (
          <li key={f.proposal_id} className="text-sm">
            <Link href={`/tickets/${f.ticket_id}`} className="font-mono text-xs text-indigo-700 hover:underline">
              {f.ticket_id}
            </Link>
            <span className="ml-2 font-mono text-xs text-slate-500">{f.root_cause_object}</span>
            <p className="mt-0.5 line-clamp-2 text-xs text-slate-600">{f.summary.replace(/\[[^\]]+\]/g, "")}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
