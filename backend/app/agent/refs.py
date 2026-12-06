"""Numbered evidence and object lists, and mapping a model's numbers back to real IDs.

Small models copy long IDs like ``auth:AGR_1251/AGR_NAME=Z_FI_AP_CLERK,FIELD=BUKRS,OBJECT=F_BKPF_BUK``
badly. Instead the prompt shows two numbered lists and the model answers with
numbers: ``[E3]`` to cite evidence, ``root_cause_object_index: 2`` for the object.
This module turns those numbers back into the exact IDs before any validation
runs, so the checks themselves are unchanged. The old string fields are still
accepted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.models import EvidenceRecord

_EVIDENCE_REF = re.compile(r"\[\s*E(\d+)\s*\]", re.IGNORECASE)


def evidence_object(evidence_id: str) -> str | None:
    """The object an evidence ID points at (``config:T001K/BWKEY=1100#absent`` -> ``T001K/BWKEY=1100``)."""
    prefix, _, rest = evidence_id.partition(":")
    if prefix not in ("config", "auth", "md", "plan", "wms") or rest.startswith("SU53/"):
        return None
    return rest.removesuffix("#absent")


@dataclass
class References:
    """The numbered lists shown to the model for one prompt."""

    evidence: list[EvidenceRecord]
    objects: list[str]
    absent: set[str]

    @classmethod
    def build(cls, shown: list[EvidenceRecord], pool: list[EvidenceRecord]) -> References:
        """``shown`` becomes E1..En; objects come from ``shown`` first, then the rest of the pool."""
        objects: list[str] = []
        absent: set[str] = set()
        for r in [*shown, *pool]:
            obj = evidence_object(r.id)
            if obj is None:
                continue
            if r.id.endswith("#absent"):
                absent.add(obj)
            if obj not in objects:
                objects.append(obj)
        return cls(evidence=list(shown), objects=objects, absent=absent)

    def render_evidence(self) -> str:
        if not self.evidence:
            return "(no evidence was collected)"
        return "\n".join(f"E{i} [{r.id}] {r.text}" for i, r in enumerate(self.evidence, 1))

    def render_objects(self) -> str:
        if not self.objects:
            return "(no table records were returned)"
        return "\n".join(
            f"O{i} {o}" + (" (row does not exist)" if o in self.absent else "")
            for i, o in enumerate(self.objects, 1)
        )

    # ------------------------------------------------------------------ resolution

    def _evidence_id(self, n: int, problems: list[str]) -> str | None:
        if 1 <= n <= len(self.evidence):
            return self.evidence[n - 1].id
        problems.append(
            f"E{n} is not in the evidence list (valid: E1 to E{len(self.evidence)})"
            if self.evidence
            else f"E{n} cited, but the evidence list is empty"
        )
        return None

    def resolve(self, raw: dict[str, Any]) -> list[str]:
        """Replace numbers in a diagnosis reply with real IDs, in place. Returns problems."""
        problems: list[str] = []

        def sub(m: re.Match[str]) -> str:
            ev_id = self._evidence_id(int(m[1]), problems)
            return f"[{ev_id}]" if ev_id else m[0]

        if isinstance(raw.get("root_cause"), str):
            raw["root_cause"] = _EVIDENCE_REF.sub(sub, raw["root_cause"])

        citations = []
        for c in raw.get("evidence") or []:
            if isinstance(c, int | str) and not isinstance(c, bool):
                c = {"ref": c}
            if not isinstance(c, dict):
                continue
            ref = c.get("ref", c.get("index"))
            ev_id: str | None = c.get("id") if isinstance(c.get("id"), str) else None
            if ref is not None and ev_id is None:
                n = _number(ref, "E")
                if n is None:
                    problems.append(f"evidence ref {ref!r} is not a number like 3 or 'E3'")
                else:
                    ev_id = self._evidence_id(n, problems)
            if ev_id:
                citations.append(
                    {"id": ev_id.strip().strip("[]").strip(), "why": str(c.get("why", ""))}
                )
        raw["evidence"] = citations

        index = raw.get("root_cause_object_index")
        if index is not None and not raw.get("escalate"):
            n = _number(index, "O")
            if n is None or not 1 <= n <= len(self.objects):
                problems.append(
                    f"root_cause_object_index {index!r} is not in the candidate objects list "
                    f"(valid: 1 to {len(self.objects)})"
                )
            else:
                raw["root_cause_object"] = self.objects[n - 1]
        return problems


def _number(value: Any, prefix: str) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        m = re.fullmatch(rf"\s*\[?\s*{prefix}?(\d+)\s*\]?\s*", value, re.IGNORECASE)
        return int(m[1]) if m else None
    return None
