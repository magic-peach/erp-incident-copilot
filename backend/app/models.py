"""Pydantic models shared by the agent, the fix pipeline, the store and the API."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal["config", "auth", "job", "interface", "master_data", "unknown"]


class Ticket(BaseModel):
    """A support ticket as a business user raised it."""

    id: str
    title: str
    description: str
    reported_by: str
    priority: str
    system: str
    created_at: str


# --------------------------------------------------------------------------- evidence


class EvidenceRecord(BaseModel):
    """One record returned by a read-only tool, with a stable ID the reasoner can cite."""

    id: str
    source: str
    text: str
    data: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """What a tool call returned: records plus an optional note (e.g. 'no log for that date')."""

    tool: str
    args: dict[str, Any]
    records: list[EvidenceRecord] = Field(default_factory=list)
    note: str | None = None


# --------------------------------------------------------------------------- change sets


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InsertRow(_Op):
    """Add a row to a table. Fails if a row with the same key exists."""

    op: Literal["insert_row"] = "insert_row"
    table: str
    key: dict[str, str]
    values: dict[str, Any] = Field(default_factory=dict)


class UpdateRow(_Op):
    """Change one field of one row. `old` must match the current value."""

    op: Literal["update_row"] = "update_row"
    table: str
    key: dict[str, str]
    field: str
    old: Any
    new: Any


class AddAuthValue(_Op):
    """Add a value to a role's authorization field (AGR_1251)."""

    op: Literal["add_auth_value"] = "add_auth_value"
    role: str
    object: str
    field: str
    value: str


class DeleteRow(_Op):
    """Remove a row. Only used in rollback plans, never in a proposed fix."""

    op: Literal["delete_row"] = "delete_row"
    table: str
    key: dict[str, str]


class RemoveAuthValue(_Op):
    """Remove a value from a role field. Only used in rollback plans."""

    op: Literal["remove_auth_value"] = "remove_auth_value"
    role: str
    object: str
    field: str
    value: str


ChangeOp = Annotated[
    InsertRow | UpdateRow | AddAuthValue | DeleteRow | RemoveAuthValue,
    Field(discriminator="op"),
]
FORWARD_OPS = ("insert_row", "update_row", "add_auth_value")


class ProposedFix(BaseModel):
    """A minimal, structured change. Never free-form code."""

    type: str
    description: str
    change_set: list[ChangeOp] = Field(min_length=1)

    @model_validator(mode="after")
    def _forward_ops_only(self) -> ProposedFix:
        for op in self.change_set:
            if op.op not in FORWARD_OPS:
                raise ValueError(f"op '{op.op}' is not allowed in a proposed fix")
        return self


# --------------------------------------------------------------------------- agent output


class Citation(BaseModel):
    id: str
    why: str


class DiagnosisDraft(BaseModel):
    """The first model call's answer: cause, object, citations, confidence. No fix yet."""

    ticket_id: str
    root_cause: str
    root_cause_category: Category
    root_cause_object: str | None = None
    evidence: list[Citation] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    escalate: bool = False
    escalation_reason: str | None = None


class Diagnosis(DiagnosisDraft):
    """The reasoner's final structured answer for one ticket, with the fix if there is one."""

    proposed_fix: ProposedFix | None = None

    @model_validator(mode="after")
    def _fix_or_escalate(self) -> Diagnosis:
        if not self.escalate and self.proposed_fix is None:
            raise ValueError("a non-escalated diagnosis needs a proposed_fix")
        return self


class LLMCall(BaseModel):
    """Bookkeeping for one model call, whichever provider served it."""

    purpose: str
    provider: str
    backend: str
    model: str
    latency_ms: float
    failovers: int = 0
    cached: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tokens_estimated: bool = True
    # USD as reported by the provider (the router); None means the eval prices the tokens.
    cost_usd: float | None = None
    # Ollama only: the context size sent with the call, and whether the prompt plus the
    # largest allowed answer exceeded it (Ollama would cut the prompt or the answer).
    num_ctx: int | None = None
    context_tight: bool = False

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class FixAttempt(BaseModel):
    """One try of the fix call: whether its change set passed the dry run."""

    attempt: int
    ok: bool
    problems: list[str] = Field(default_factory=list)
    matched_suggestion: str | None = None
    # The change set tried (so the eval can score fixes the verifier rejected).
    change_set: list[dict[str, Any]] | None = None
    # VERIFIER=on: {"verdict": "accept"|"reject", "unexplained": [...], "notes": [...]}.
    verifier: dict[str, Any] | None = None


class Investigation(BaseModel):
    """Everything one agent run produced: the diagnosis plus how it got there."""

    ticket_id: str
    diagnosis: Diagnosis
    tool_results: list[ToolResult]
    llm_calls: list[LLMCall]
    validation_errors: list[str] = Field(default_factory=list)
    # The validated first-call diagnosis before the confidence threshold was applied.
    # Lets the eval sweep thresholds without calling the model again.
    draft: DiagnosisDraft | None = None
    fix_attempts: list[FixAttempt] = Field(default_factory=list)
    fix_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    # HYBRID=on: rule candidates shown, the model's verdicts and which path won.
    hybrid: dict[str, Any] | None = None
    # VOTES>1: each sample's (category, object) answer and the share that agreed.
    votes: list[dict[str, Any]] = Field(default_factory=list)
    vote_agreement: float | None = None

    def evidence_pool(self) -> dict[str, EvidenceRecord]:
        """All records the tools returned, keyed by evidence ID."""
        return {r.id: r for t in self.tool_results for r in t.records}


# --------------------------------------------------------------------------- API payloads


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = ""
    actor: str = "consultant"
    # BLAST_RADIUS=on: a high-risk approval needs this typed phrase (e.g. "APPROVE T-1102").
    confirmation: str | None = None


class RollbackRequest(BaseModel):
    actor: str = "consultant"


class RowDiff(BaseModel):
    """Before/after state of one row touched by a change set."""

    table: str
    key: dict[str, str]
    before: dict[str, Any] | None
    after: dict[str, Any] | None
