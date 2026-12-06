"""Learning from approved fixes (MEMORY=on).

Every approved fix is kept in the fix library; a fix that was later rolled back stays
there as a negative example. For a new ticket the most similar past fixes are found by
BM25 over the past ticket's text, root cause and object, and handed to the reasoner as
records with IDs like ``memory:FIX-0007``. The model may cite them, but a past fix can
only support a diagnosis: every root-cause sentence still needs a citation of current
evidence (``check_citations`` enforces it), and a memory record is never the object of
a root cause.

BM25 is implemented here (no dependency). Each ``FixMemory`` is its own store: the
console builds one from its fix library, and the eval builds one per run, so nothing
leaks between runs or splits.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.models import EvidenceRecord, Ticket, ToolResult

PREFIX = "memory:"
TOOL = "similar_fixes"
_TOKEN = re.compile(r"[a-z0-9]+")
_BRACKETS = re.compile(r"\s*\[[^\[\]]*\]")
K1, B = 1.5, 0.75
# Words that say nothing about a ticket: without this, two unrelated tickets that both
# contain "the" or "please" match whenever the library is small. The second half is the
# conversational filler users write in tickets.
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "cannot",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "i",
        "in",
        "is",
        "it",
        "its",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "since",
        "so",
        "that",
        "the",
        "their",
        "there",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "with",
        "without",
        "won",
        "t",
        "s",
        "again",
        "any",
        "all",
        "also",
        "been",
        "some",
        "still",
        "today",
        "yesterday",
        "hi",
        "hello",
        "please",
        "thanks",
        "thank",
        "urgent",
        "urgently",
        "asap",
        "didn",
        "doesn",
        "isn",
        "wasn",
        "last",
        "night",
        "morning",
        "now",
        "just",
        "fine",
        "worked",
        "works",
        "check",
        "done",
        "until",
        "start",
        "started",
        "same",
        "get",
        "got",
        "getting",
        "help",
        "you",
        "me",
        "us",
    ]
)
# A past fix counts as similar only if it shares at least this many distinct query terms.
MIN_SHARED = 2


def fix_id(number: int) -> str:
    return f"FIX-{number:04d}"


def is_memory(evidence_id: str) -> bool:
    return evidence_id.startswith(PREFIX)


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1 and t not in STOPWORDS]


@dataclass(frozen=True)
class MemoryEntry:
    """One past fix: the ticket it fixed, what was changed, and whether it held."""

    number: int
    ticket_id: str
    ticket_text: str
    category: str
    root_cause_object: str | None
    fix_type: str
    change_set: list[dict[str, Any]]
    summary: str
    approved_at: str = ""
    rolled_back: bool = False

    @property
    def id(self) -> str:
        return f"{PREFIX}{fix_id(self.number)}"

    def document(self) -> list[str]:
        return tokens(
            f"{self.ticket_text} {self.category} {self.root_cause_object or ''} {self.summary}"
        )

    def record(self) -> EvidenceRecord:
        ops = "; ".join(_describe(op) for op in self.change_set) or "no change"
        summary = _BRACKETS.sub("", self.summary).strip()
        outcome = (
            "ROLLED BACK after approval: this fix did not resolve the problem. Do not repeat it "
            "unless current evidence shows why it would work now."
            if self.rolled_back
            else "Approved and still in place."
        )
        text = (
            f"Past fix {fix_id(self.number)} for {self.ticket_id} ({self.ticket_text[:120]}): "
            f"{self.category} issue on {self.root_cause_object or 'no object'}; "
            f"{self.fix_type}: {ops}. {summary[:240]} {outcome}"
        )
        return EvidenceRecord(
            id=self.id,
            source="memory",
            text=text,
            data={
                "fix": fix_id(self.number),
                "ticket_id": self.ticket_id,
                "category": self.category,
                "root_cause_object": self.root_cause_object,
                "fix_type": self.fix_type,
                "change_set": self.change_set,
                "rolled_back": self.rolled_back,
                "approved_at": self.approved_at,
            },
        )


def _describe(op: dict[str, Any]) -> str:
    kind = op.get("op", "")
    if kind == "add_auth_value":
        return f"add {op.get('value')} to {op.get('object')}/{op.get('field')} in {op.get('role')}"
    key = ",".join(f"{k}={v}" for k, v in (op.get("key") or {}).items())
    if kind == "update_row":
        return f"set {op.get('table')}/{key} {op.get('field')} {op.get('old')!r}->{op.get('new')!r}"
    return f"{kind} {op.get('table')}/{key}"


@dataclass
class FixMemory:
    """A searchable set of past fixes."""

    entries: list[MemoryEntry] = field(default_factory=list)
    limit: int = 3

    def add(self, entry: MemoryEntry) -> None:
        self.entries.append(entry)

    def next_number(self) -> int:
        return max((e.number for e in self.entries), default=0) + 1

    def search(
        self, query: str, *, exclude_ticket: str | None = None, limit: int | None = None
    ) -> list[tuple[MemoryEntry, float]]:
        """Entries ranked by BM25 against ``query``.

        Only entries that share at least ``MIN_SHARED`` distinct terms with the query count.
        """
        pool = [e for e in self.entries if e.ticket_id != exclude_ticket]
        if not pool:
            return []
        docs = [e.document() for e in pool]
        avg = sum(len(d) for d in docs) / len(docs) or 1.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        n = len(docs)
        q = set(tokens(query))
        scored: list[tuple[MemoryEntry, float]] = []
        for entry, doc in zip(pool, docs, strict=True):
            tf = Counter(doc)
            if len(q & tf.keys()) < MIN_SHARED:
                continue
            s = 0.0
            for t in q:
                if t not in tf:
                    continue
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (K1 + 1) / (tf[t] + K1 * (1 - B + B * len(doc) / avg))
            if s > 0:
                scored.append((entry, s))
        scored.sort(key=lambda x: (-x[1], x[0].number))
        return scored[: self.limit if limit is None else limit]

    def result(self, ticket: Ticket) -> ToolResult | None:
        """The similar past fixes for ``ticket`` as a tool result, or None if there are none."""
        hits = self.search(f"{ticket.title} {ticket.description}", exclude_ticket=ticket.id)
        if not hits:
            return None
        return ToolResult(
            tool=TOOL,
            args={"ticket_id": ticket.id},
            records=[e.record() for e, _ in hits],
            note=(
                "Past fixes are context, not proof: cite current evidence in every sentence too."
            ),
        )


def entries_from_library(
    rows: Iterable[dict[str, Any]], ticket_text: dict[str, str]
) -> list[MemoryEntry]:
    """Memory entries from the store's fix library rows (rolled-back ones included)."""
    return [
        MemoryEntry(
            number=int(r["proposal_id"]),
            ticket_id=r["ticket_id"],
            ticket_text=ticket_text.get(r["ticket_id"], ""),
            category=r["category"],
            root_cause_object=r["root_cause_object"],
            fix_type=r["fix_type"],
            change_set=list(r["change_set"]),
            summary=r["summary"],
            approved_at=r["approved_at"],
            rolled_back=bool(r["rolled_back"]),
        )
        for r in rows
    ]
