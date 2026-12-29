"""The agent's evidence (spec EPIC-06-08 §7.5; E8-04): the shared check in ``ai`` (E7-01), on
a Person's profile chunks, in the agent's own types. Pure functions, no I/O.

:func:`app.modules.ai.service.verify_evidence` does the checking: a quote is kept only if it is
in a chunk given to that candidate (normalised) and 8 to 300 characters long, cut from the
chunk's stored text; a ``met`` or ``partial`` verdict left with no valid quote becomes
**``unverified``** and counts for nothing. The agent gives no source text: its chunks are the
Person's profile, whose ``verbatim`` flag says whether a chunk is the resume's own words.

Scores (§7.2): a candidate's ``must_have_score`` is ``(met + 0.5 × partial) / must-haves``, over
the brief's searchable must-haves, with verified verdicts only; ``nice_score`` is the same over
the nice-to-haves.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.modules.agents.schemas_v2 import Evidence, Verdict, VerdictKind
from app.modules.ai.schemas import CandidateAssessment, JobBrief, Passage
from app.modules.ai.service import verify_evidence
from app.modules.talent.schemas import StoredProfileChunk


@dataclass
class Checked:
    """One candidate's verified assessment."""

    verdicts: list[Verdict] = field(default_factory=list)
    quotes: int = 0  # all the quotes the model gave
    dropped: int = 0  # the ones that failed a check
    met_count: int = 0  # must-haves met, verified
    must_have_count: int = 0  # searchable must-haves
    must_have_score: float = 0.0
    nice_score: float = 0.0

    @property
    def has_verified_met(self) -> bool:
        return any(v.verdict is VerdictKind.met for v in self.verdicts)

    def stored_verdicts(self) -> list[dict[str, Any]]:
        """The verdicts as ``agent_suggestions.verdicts`` stores them (the API's shape)."""
        return [v.model_dump(mode="json") for v in self.verdicts]


def verify(
    brief: JobBrief,
    assessment: CandidateAssessment,
    chunks: Mapping[str, StoredProfileChunk],
) -> Checked:
    """Check every quote of ``assessment`` against the ``chunks`` given to the candidate (by
    id, as given to ``assess_candidate``) and score what survives."""
    passages = {
        key: Passage(id=str(chunk.id), text=chunk.text, label=chunk.label, verbatim=chunk.verbatim)
        for key, chunk in chunks.items()
    }
    checked = verify_evidence(brief, assessment, passages)
    return Checked(
        verdicts=[
            Verdict(
                requirement_id=v.requirement_id,
                requirement=v.requirement,
                must_have=v.must_have,
                verdict=VerdictKind(v.verdict),
                evidence=[
                    Evidence(
                        chunk_id=uuid.UUID(q.passage_id),
                        quote=q.quote,
                        label=q.label,
                        verbatim=q.verbatim,
                    )
                    for q in v.evidence
                ],
            )
            for v in checked.verdicts
        ],
        quotes=checked.quotes,
        dropped=checked.dropped,
        met_count=checked.met_count,
        must_have_count=checked.must_have_count,
        must_have_score=checked.must_have_score,
        nice_score=checked.nice_score,
    )
