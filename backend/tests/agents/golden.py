"""The golden set in a throwaway database, for the agents' tests that run the whole graph on it
(E8-04's golden run, E8-08's evaluation)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import Engine, create_engine, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.devtools import golden_data, golden_talent
from app.devtools.golden_data import GoldenSet
from app.modules.identity.models import Agency
from app.platform.config import settings
from app.platform.tenancy import bind
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID


@contextmanager
def golden_database(name: str) -> Iterator[tuple[Engine, GoldenSet]]:
    """The 144 golden People loaded the way the pipeline would (``golden_talent.load_in_process``:
    fake extraction, matching, chunking, embeddings) into the default agency of a throwaway
    database ``name``; the application role's engine on it, and the set."""
    with (
        pytest.MonkeyPatch.context() as patch,
        postgres.throwaway_database(name) as owner,
    ):
        patch.setattr(settings, "AI_PROVIDER", "fake")
        with owner.begin() as connection:
            connection.execute(
                update(Agency)
                .where(Agency.id == DEFAULT_AGENCY_ID)
                .values(features=["semantic_search"])
            )
        url = postgres.as_role(owner, postgres.APP_ROLE)
        app = create_engine(url, poolclass=NullPool)

        def open_session() -> Session:
            session = Session(app)
            bind(session, DEFAULT_AGENCY_ID)
            return session

        golden = golden_data.build()
        golden_talent.load_in_process(open_session, golden)
        try:
            yield app, golden
        finally:
            app.dispose()
