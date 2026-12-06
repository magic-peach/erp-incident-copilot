// Typed client for the FastAPI backend.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Category = "config" | "auth" | "job" | "interface" | "master_data" | "unknown";
export type ProposalStatus =
  | "proposed"
  | "escalated"
  | "approved"
  | "rejected"
  | "applied"
  | "apply_failed"
  | "rolled_back";

export interface Ticket {
  id: string;
  title: string;
  description: string;
  reported_by: string;
  priority: string;
  system: string;
  created_at: string;
}

export interface ProposalSummary {
  id: number;
  status: ProposalStatus;
  created_at: string;
  category: Category;
  confidence: number;
  escalate: boolean;
}

export type TicketSource = "console" | "auditor" | "email" | "slack";

export interface QueueItem extends Ticket {
  source?: TicketSource;
  proposal: ProposalSummary | null;
}

export interface Features {
  memory: boolean;
  blast_radius: boolean;
  auditor: boolean;
  intake: boolean;
}

export type RiskLevel = "low" | "medium" | "high";

export interface BlastRadius {
  level: RiskLevel;
  reasons: string[];
  summary: string;
  objects: string[];
  systems: string[];
  processes: { id: string; name: string }[];
  dependent_rows: string[];
  dependent_count: number;
  jobs: string[];
  interfaces: string[];
  users: string[];
  roles: string[];
  confirmation: string | null;
}

export interface FixRecord {
  id: string;
  fix: string;
  ticket_id: string;
  ticket_title?: string;
  category: Category;
  root_cause_object: string | null;
  fix_type: string;
  change_set: ChangeOp[];
  rolled_back: boolean;
  approved_at: string;
  summary: string;
  score?: number;
}

export interface Outcomes {
  proposals: number;
  simulated: number;
  outcomes: Record<"approved" | "rejected" | "escalated" | "proposed" | "apply_failed", number>;
  rolled_back: number;
  approval_rate: number | null;
  rollback_rate: number | null;
  high_risk_approved: number;
  median_minutes_to_proposal: number | null;
  median_minutes_to_decision: number | null;
  by_category: Record<string, number>;
  by_source: Record<string, number>;
  by_day: ({ day: string } & Record<string, number | string>)[];
  hours_saved_estimate: number;
  assumptions: Record<string, number>;
  estimate_note: string;
}

export interface Finding {
  id: string;
  rule: string;
  severity: RiskLevel;
  object: string;
  title: string;
  detail: string;
  impact: string;
  citations: string[];
  fix: { type: string; description: string; change_set: ChangeOp[] } | null;
  ticket_id: string | null;
}

export interface EvidenceRecord {
  id: string;
  source: string;
  text: string;
  data: Record<string, unknown>;
}

export interface ToolResult {
  tool: string;
  args: Record<string, unknown>;
  records: EvidenceRecord[];
  note: string | null;
}

export interface ChangeOp {
  op: string;
  [field: string]: unknown;
}

export interface Diagnosis {
  ticket_id: string;
  root_cause: string;
  root_cause_category: Category;
  root_cause_object: string | null;
  evidence: { id: string; why: string }[];
  proposed_fix: { type: string; description: string; change_set: ChangeOp[] } | null;
  confidence: number;
  escalate: boolean;
  escalation_reason: string | null;
}

export interface LLMCall {
  purpose: string;
  provider: string;
  backend: string;
  model: string;
  latency_ms: number;
  failovers: number;
  cached: boolean;
}

export interface RowDiff {
  table: string;
  key: Record<string, string>;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
}

export interface Proposal {
  id: number;
  ticket_id: string;
  created_at: string;
  status: ProposalStatus;
  investigation: {
    ticket_id: string;
    diagnosis: Diagnosis;
    tool_results: ToolResult[];
    llm_calls: LLMCall[];
    validation_errors: string[];
  };
  plan: { diffs: RowDiff[]; rollback: ChangeOp[]; blast_radius?: BlastRadius } | null;
  plan_error: string | null;
  decision: { decision: string; comment: string; actor: string; at: string } | null;
  application: {
    diff: RowDiff[];
    applied_at: string;
    applied_by: string;
    rolled_back_at: string | null;
    rolled_back_by: string | null;
  } | null;
}

// Without MEMORY: fix-library rows (proposal_id). With MEMORY: BM25 hits (id, rolled_back, score).
export interface SimilarFix {
  proposal_id?: number;
  id?: string;
  ticket_id: string;
  root_cause_object: string | null;
  fix_type: string;
  summary: string;
  approved_at: string;
  rolled_back?: boolean;
  score?: number;
}

export interface AuditEntry {
  id: number;
  at: string;
  actor: string;
  action: string;
  ticket_id: string | null;
  proposal_id: number | null;
  detail: Record<string, unknown>;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      // keep the status text
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  tickets: () => request<QueueItem[]>("/tickets"),
  ticket: (id: string) => request<Ticket & { proposal_ids: number[] }>(`/tickets/${id}`),
  investigate: (id: string) => request<Proposal>(`/tickets/${id}/investigate`, { method: "POST" }),
  proposal: (id: number) => request<Proposal>(`/proposals/${id}`),
  similar: (id: number) => request<SimilarFix[]>(`/proposals/${id}/similar`),
  decide: (
    id: number,
    decision: "approve" | "reject",
    comment: string,
    actor: string,
    confirmation?: string,
  ) =>
    request<Proposal>(`/proposals/${id}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision, comment, actor, confirmation: confirmation || null }),
    }),
  health: () => request<{ status: string; provider: string; features: Features }>("/health"),
  fixes: () => request<FixRecord[]>("/fixes"),
  outcomes: () => request<Outcomes>("/outcomes"),
  outcomesCsvUrl: `${API_URL}/outcomes.csv`,
  findings: () => request<Finding[]>("/auditor/findings"),
  ticketFromFinding: (id: string) =>
    request<Ticket>(`/auditor/findings/${id}/ticket`, { method: "POST" }),
  rollback: (id: number, actor: string) =>
    request<Proposal>(`/proposals/${id}/rollback`, {
      method: "POST",
      body: JSON.stringify({ actor }),
    }),
  audit: () => request<AuditEntry[]>("/audit"),
};

export function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}
