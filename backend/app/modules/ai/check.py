"""Smoke test of the configured AI provider: ``python -m app.modules.ai.check``.

Makes one embedding call and one generation call (job description parsing, the smallest prompt)
through :func:`~app.modules.ai.service.get_ai_service`, with the settings the app would use
(``AI_PROVIDER``, ``GEMINI_API_KEY``, the ``GEMINI_*`` models), and prints what came back and
the usage each call reported. Exit status 0 when both calls worked, 1 otherwise.

For the owner, after changing the key or a model (README, "Gemini models"). With
``AI_PROVIDER=gemini`` it calls Google and costs a few hundred tokens; CI and the tests never run
it against the real API. It prints no secret: only the provider, the model names and the
answers to fixed, fictional inputs.
"""

import asyncio
import math
import sys

from app.modules.ai.service import Usage, get_ai_service, metered
from app.platform.config import settings

QUERY = "Senior Python engineer with payments experience"
JOB_DESCRIPTION = (
    "Senior Backend Engineer. 6+ years building payment APIs with Python, FastAPI and "
    "PostgreSQL; Kubernetes on AWS a plus."
)


def _usage(usage: Usage) -> str:
    return (
        f"model={usage.model or '-'} calls={usage.calls} input_tokens={usage.input_tokens} "
        f"output_tokens={usage.output_tokens} embedding_tokens={usage.embedding_tokens}"
    )


def main() -> int:
    ai = get_ai_service()
    print(f"AI_PROVIDER={settings.AI_PROVIDER}")
    if settings.AI_PROVIDER == "gemini":
        print(f"GEMINI_MODEL={settings.GEMINI_MODEL} GEMINI_JD_MODEL={settings.GEMINI_JD_MODEL}")
    ok = True

    try:
        with metered() as meter:
            embedding = ai.embed_query(QUERY)
        norm = math.sqrt(math.fsum(v * v for v in embedding.values))
        print(
            f"embedding: OK {embedding.model}, {len(embedding.values)} dimensions, "
            f"norm {norm:.4f}; {_usage(meter.total)}"
        )
    except Exception as e:  # report every failure, then go on
        ok = False
        print(f"embedding: FAILED {type(e).__name__}: {e}")

    try:
        with metered() as meter:
            parsed = asyncio.run(ai.parse_job_description(JOB_DESCRIPTION))
        print(f"generation: OK {parsed.model_dump()}; {_usage(meter.total)}")
    except Exception as e:  # report every failure, then go on
        ok = False
        print(f"generation: FAILED {type(e).__name__}: {e}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
