"""A signed-in principal for tests that skip signing in (spec §11.1: most contract tests override
``current_principal`` with an owner of the test agency, to keep them short).

Every principal is a signed-in member (E2-11 removed the anonymous development fallback), so the
stand-in has a user, a membership and a session too. Their ids are fixed and name no row: nothing
can sign in as it, and a lookup of its user finds nobody (as for an inviter whose account is
gone). Tests that need real users, cookies and CSRF tokens use ``auth_client`` and ``users``
(``tests/identity/conftest.py``) instead.

Never import ``app`` at module level here: conftest files import this module before the test
session has configured the environment (``tests/conftest.py``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from fastapi import FastAPI

    from app.modules.identity.schemas import Feature, Principal, Role

STAND_IN_USER_ID: Final = uuid.UUID("00000000-0000-4000-8000-0000000051a1")
STAND_IN_MEMBERSHIP_ID: Final = uuid.UUID("00000000-0000-4000-8000-0000000051a2")


def signed_in_principal(
    agency_id: uuid.UUID | None = None,
    role: Role | None = None,
    features: frozenset[Feature] = frozenset(),
    client_ids: frozenset[uuid.UUID] | None = None,
    *,
    user_id: uuid.UUID = STAND_IN_USER_ID,
    blind_review_default: bool = False,
) -> Principal:
    """A member of ``agency_id`` (default: the default agency, the one ``db_session`` is bound
    to) with ``role`` (default: owner), in an agency with ``features`` on; limited to
    ``client_ids`` when given (a recruiter or a viewer), else with every client."""
    from app.modules.identity.schemas import ActiveMembership, Principal, Role, SignedIn
    from tests.default_agency import DEFAULT_AGENCY_ID

    agency = agency_id or DEFAULT_AGENCY_ID
    membership = ActiveMembership(
        id=STAND_IN_MEMBERSHIP_ID,
        agency_id=agency,
        agency_name="Test agency",
        role=role or Role.owner,
        all_clients=client_ids is None,
        client_ids=client_ids or frozenset(),
        agency_features=features,
        blind_review_default=blind_review_default,
    )
    session = SignedIn(
        token="stand-in-session",  # not a credential: no session row has its hash
        id_hash=b"",
        user_id=user_id,
        email="stand-in@example.com",
        display_name="Stand-in owner",
        active_agency_id=agency,
        absolute_expires_at=datetime(2100, 1, 1, tzinfo=UTC),
        membership=membership,
    )
    return Principal(
        agency_id=agency,
        role=membership.role,
        scope=replace(membership.scope, viewer_id=user_id),
        user_id=user_id,
        membership_id=STAND_IN_MEMBERSHIP_ID,
        session=session,
    )


@contextmanager
def acting_as(app: FastAPI, principal: Principal) -> Iterator[None]:
    """Every ``/api/v2`` request inside the block acts as ``principal`` (an override of
    ``current_principal``, as the ``client`` fixture does), whatever cookies it carries."""
    from app.modules.identity.dependencies import current_principal
    from tests.conftest import _fastapi_apps

    apps = _fastapi_apps(app)
    for each in apps:
        each.dependency_overrides[current_principal] = lambda: principal
    try:
        yield
    finally:
        for each in apps:
            each.dependency_overrides.pop(current_principal, None)
