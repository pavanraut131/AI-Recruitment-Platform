"""The ``agents`` module (spec EPIC-06-08 §5, §7; ADR 0014): agent runs on LangGraph.

E8-01 brings the runtime only: the checkpointer under row-level security
(:mod:`app.modules.agents.checkpointer`) and a toy graph run and resumed by two Celery tasks
(:mod:`app.modules.agents.toy`, :mod:`app.modules.agents.tasks`), which prove ADR 0014's
assumptions before the real graph (E8-04) replaces the toy.

Only this module imports ``langgraph`` (import-linter ``langgraph-only-in-agents``), and nothing
imports ``langchain*`` (``no-langchain``): nodes call the ``ai`` service, never a LangChain model.
"""
