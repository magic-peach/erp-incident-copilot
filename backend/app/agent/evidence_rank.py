"""Rank evidence records so a prompt carries the most useful ones, not all of them.

Investigations can return hundreds of records (whole role menus, every row of a
config table). Sending all of them costs tokens and buries the signal. Records
are scored on four plain features:

- the record mentions an object or key the ticket names (plant 1100, job name, IDoc number);
- the record reads like an error (cancelled, locked, status 51, absent row);
- the record is dated close to when the ticket was raised;
- the record is part of a change trail (CDHDR/E070, or a row those records point at).

Records the model already cited are always kept, so a retry can't lose them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date

from app.models import EvidenceRecord, Ticket

DEFAULT_TOP_K = 40
TEXT_LIMIT = 200

_SEVERE = re.compile(
    r"cancel|fail|error|locked|lock|not exist|does not|exhausted|missing|no row|"
    r"no authori|rc=4|status 51|status 56|blocked|expired|not released|inactive",
    re.IGNORECASE,
)
SEVERE = _SEVERE  # also used by the verifier to pick the cited error records
_DATE_PATTERNS = (
    re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b"),
    re.compile(r"\b(20\d\d)(\d\d)(\d\d)\b"),
)
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{3,}")
_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "not",
    "since",
    "from",
    "this",
    "that",
    "our",
    "are",
    "was",
    "has",
    "have",
    "but",
    "all",
    "any",
    "can",
    "cannot",
    "can't",
    "today",
    "yesterday",
    "again",
    "error",
    "issue",
    "problem",
    "please",
    "users",
    "user",
    "system",
    "new",
    "now",
    "when",
}


def ticket_terms(ticket: Ticket) -> set[str]:
    """Distinctive tokens from the ticket: codes, numbers, names (lower-cased)."""
    words = _TOKEN.findall(f"{ticket.title} {ticket.description} {ticket.reported_by}")
    terms = set()
    for w in words:
        low = w.lower()
        if low in _STOPWORDS:
            continue
        # Codes and numbers are distinctive; plain lower-case words only if long.
        if any(c.isdigit() for c in w) or w.isupper() or "_" in w or len(w) >= 8:
            terms.add(low)
    return terms


def _record_date(record: EvidenceRecord) -> date | None:
    for pattern in _DATE_PATTERNS:
        m = pattern.search(f"{record.id} {record.text}")
        if m:
            try:
                return date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                continue
    return None


def _change_trail_objects(records: Iterable[EvidenceRecord]) -> set[str]:
    """Object keys named by change documents and transports in the pool."""
    objects: set[str] = set()
    for r in records:
        if r.source == "CDHDR":
            objects.add(f"{r.data.get('TABNAME')}/{r.data.get('TABKEY')}".upper())
        elif r.source == "E070":
            objects.update(str(o).upper() for o in r.data.get("OBJECTS", []))
    return objects


def score_record(
    record: EvidenceRecord, terms: set[str], incident: date | None, trail: set[str]
) -> float:
    """Higher is more useful. Deterministic."""
    text = f"{record.id} {record.text}".lower()
    s = 3.0 * sum(1 for t in terms if t in text)
    if _SEVERE.search(record.text) or record.id.endswith("#absent"):
        s += 2.0
    when = _record_date(record)
    if incident and when:
        gap = abs((incident - when).days)
        s += 2.0 if gap <= 1 else 1.0 if gap <= 3 else 0.0
    if record.source in ("CDHDR", "E070"):
        s += 1.0
    obj = record.id.partition(":")[2].removesuffix("#absent").upper()
    if obj and obj in trail:
        s += 2.0
    return s


def rank_evidence(
    records: list[EvidenceRecord],
    ticket: Ticket,
    *,
    top_k: int = DEFAULT_TOP_K,
    keep: Iterable[str] = (),
) -> list[EvidenceRecord]:
    """The ``top_k`` most useful records, plus every record whose ID is in ``keep``.

    Order: kept records first, then by score (ties keep collection order). Texts are
    cut to ``TEXT_LIMIT`` characters.
    """
    unique = list({r.id: r for r in records}.values())
    terms = ticket_terms(ticket)
    try:
        incident: date | None = date.fromisoformat(ticket.created_at[:10])
    except ValueError:
        incident = None
    trail = _change_trail_objects(unique)
    keep_ids = set(keep)
    kept = [r for r in unique if r.id in keep_ids]
    rest = [r for r in unique if r.id not in keep_ids]
    order = sorted(
        range(len(rest)), key=lambda i: (-score_record(rest[i], terms, incident, trail), i)
    )
    chosen = kept + [rest[i] for i in order[: max(0, top_k - len(kept))]]
    return [r.model_copy(update={"text": r.text[:TEXT_LIMIT]}) for r in chosen]
