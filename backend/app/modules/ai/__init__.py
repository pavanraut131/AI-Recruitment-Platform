"""ai: all access to language models.

Public interface: ``service.py`` (the ``AIService`` protocol, its errors and the
``get_ai_service()`` factory chosen by the ``AI_PROVIDER`` setting) and ``schemas.py``
(``ExtractionResult``, ``JDParseResult``, ``Embedding``, and the agent's ``JobBrief``,
``PlannedQuery``, ``ChunkInput``, ``CandidateAssessment``, ``OutreachCandidate`` and
``OutreachDraft``). Private: the prompts, the agent's shared call code
(``agent_calls.py``), the protected-attribute check (``protected.py``), the patterns of
instructions aimed at the AI (``instructions.py``, E7-04) and the implementations
(``gemini.py``, the only importer of ``google.*`` in the app, and ``fake.py``). Depends on no
other module, only on :mod:`app.platform`.
"""
