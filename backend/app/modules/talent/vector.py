"""pgvector's ``halfvec`` column type for SQLAlchemy (spec EPIC-06-08 §6.2, ADR 0013).

A small ``UserDefinedType`` instead of the ``pgvector`` package: the vectors travel as
pgvector's text form (``[0.1,0.2,...]``), which both drivers (asyncpg and psycopg2) pass through
without a codec, and come back as a list of floats. ``halfvec`` stores half-precision floats:
values are rounded to about three significant digits on the way in.

Importing this module also teaches the PostgreSQL dialect the type's name, so reflection
(``alembic check``) reads a ``halfvec(768)`` column as :class:`HalfVector` instead of warning
about an unknown type.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.engine import Dialect
from sqlalchemy.types import UserDefinedType


def to_text(values: Sequence[float]) -> str:
    """pgvector's text form of a vector: ``[0.25,-1.0,...]``."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def from_text(value: str) -> list[float]:
    """The floats of pgvector's text form."""
    inner = value.strip().removeprefix("[").removesuffix("]")
    return [float(v) for v in inner.split(",")] if inner else []


class HalfVector(UserDefinedType[list[float]]):
    """``halfvec(dimensions)``: a list of floats in Python."""

    cache_ok = True

    def __init__(self, dimensions: int | str | None = None) -> None:
        # Reflection passes the type modifier as text ("768").
        self.dimensions = int(dimensions) if dimensions is not None else None

    def get_col_spec(self, **kw: Any) -> str:
        return "HALFVEC" if self.dimensions is None else f"HALFVEC({self.dimensions})"

    def bind_processor(self, dialect: Dialect) -> Callable[[Any], str | None]:
        dimensions = self.dimensions

        def process(value: Any) -> str | None:
            if value is None:
                return None
            if isinstance(value, str):
                return value
            if dimensions is not None and len(value) != dimensions:
                raise ValueError(f"expected {dimensions} dimensions, not {len(value)}")
            return to_text(value)

        return process

    def result_processor(
        self, dialect: Dialect, coltype: object
    ) -> Callable[[Any], list[float] | None]:
        def process(value: Any) -> list[float] | None:
            if value is None:
                return None
            return from_text(value) if isinstance(value, str) else [float(v) for v in value]

        return process


ischema_names["halfvec"] = HalfVector
