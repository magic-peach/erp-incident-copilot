import type { Category, ProposalStatus, RiskLevel, TicketSource } from "@/lib/api";

const base = "inline-flex items-center rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset";

const categoryStyle: Record<Category, string> = {
  config: "bg-sky-50 text-sky-800 ring-sky-200",
  auth: "bg-violet-50 text-violet-800 ring-violet-200",
  job: "bg-amber-50 text-amber-800 ring-amber-200",
  interface: "bg-teal-50 text-teal-800 ring-teal-200",
  master_data: "bg-rose-50 text-rose-800 ring-rose-200",
  unknown: "bg-slate-50 text-slate-600 ring-slate-200",
};

const categoryLabel: Record<Category, string> = {
  config: "Config",
  auth: "Authorization",
  job: "Background job",
  interface: "Interface",
  master_data: "Master data",
  unknown: "Unknown",
};

export function CategoryBadge({ category }: { category: Category }) {
  return <span className={`${base} ${categoryStyle[category]}`}>{categoryLabel[category]}</span>;
}

const statusStyle: Record<ProposalStatus | "new", string> = {
  new: "bg-white text-slate-600 ring-slate-300",
  proposed: "bg-indigo-50 text-indigo-800 ring-indigo-200",
  escalated: "bg-orange-50 text-orange-800 ring-orange-200",
  approved: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  applied: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  rejected: "bg-slate-100 text-slate-700 ring-slate-300",
  apply_failed: "bg-red-50 text-red-800 ring-red-200",
  rolled_back: "bg-slate-100 text-slate-700 ring-slate-300",
};

const statusLabel: Record<ProposalStatus | "new", string> = {
  new: "New",
  proposed: "Awaiting approval",
  escalated: "Escalated",
  approved: "Approved",
  applied: "Applied",
  rejected: "Rejected",
  apply_failed: "Apply failed",
  rolled_back: "Rolled back",
};

export function StatusBadge({ status }: { status: ProposalStatus | "new" }) {
  return <span className={`${base} ${statusStyle[status]}`}>{statusLabel[status]}</span>;
}

export function PriorityBadge({ priority }: { priority: string }) {
  const style =
    priority === "P1"
      ? "bg-red-50 text-red-700 ring-red-200"
      : priority === "P2"
        ? "bg-orange-50 text-orange-700 ring-orange-200"
        : "bg-slate-50 text-slate-600 ring-slate-200";
  return <span className={`${base} ${style} font-mono`}>{priority}</span>;
}

export function ConfidenceBadge({ value }: { value: number }) {
  const pct = Math.round(value * 100);
  const style =
    value >= 0.8
      ? "bg-emerald-50 text-emerald-800 ring-emerald-200"
      : value >= 0.6
        ? "bg-amber-50 text-amber-800 ring-amber-200"
        : "bg-red-50 text-red-700 ring-red-200";
  return <span className={`${base} ${style} tabular-nums`}>{pct}%</span>;
}

const riskStyle: Record<RiskLevel, string> = {
  low: "bg-emerald-50 text-emerald-800 ring-emerald-200",
  medium: "bg-amber-50 text-amber-800 ring-amber-200",
  high: "bg-red-50 text-red-700 ring-red-200",
};

// Risk always shows its word, never color alone.
export function RiskBadge({ level, prefix = "" }: { level: RiskLevel; prefix?: string }) {
  return (
    <span className={`${base} ${riskStyle[level]}`}>
      {level === "high" ? "▲ " : ""}
      {prefix}
      {level}
    </span>
  );
}

const sourceLabel: Record<TicketSource, string> = {
  console: "Console",
  auditor: "Config audit",
  email: "Email",
  slack: "Slack",
};

export function SourceBadge({ source }: { source?: TicketSource }) {
  if (!source || source === "console") return null;
  return <span className={`${base} bg-white text-slate-600 ring-slate-300`}>via {sourceLabel[source]}</span>;
}
