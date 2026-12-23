"""``app.devtools.bench_search`` (E6-04): the production refusal, and a small run end to end on a
throwaway database that leaves nothing behind."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text

from app.devtools import bench_search
from app.platform.config import settings
from tests import postgres


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    with postgres.throwaway_database("e6_04_bench") as eng:
        yield eng


def test_refuses_in_production(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(bench_search.BenchRefused, match="production"):
        bench_search.ensure_not_production()
    assert bench_search.main(["--chunks", "10", "--runs", "2"]) == 1
    assert "APP_ENV=production" in capsys.readouterr().err


def test_a_small_run_measures_and_cleans_up(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", engine.url.render_as_string(False))
    monkeypatch.setattr(settings, "SYNC_DATABASE_URL", postgres.as_role(engine, postgres.APP_ROLE))

    assert bench_search.main(["--chunks", "500", "--runs", "5"]) == 0

    out = capsys.readouterr().out
    assert "talent search, 500 chunks, 5 runs: p50 " in out
    # 500 chunks are below INDEX_EXPECTED_FROM: an exact scan is fine and does not fail the run.
    assert "HNSW index used:" in out
    with engine.connect() as connection:
        left = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM profile_chunks WHERE agency_id = :a), "
                "(SELECT count(*) FROM people WHERE agency_id = :a), "
                "to_regclass('bench_centroids'), to_regclass('bench_people_n')"
            ),
            {"a": bench_search.BENCH_AGENCY},
        ).one()
    assert tuple(left) == (0, 0, None, None)


def test_keep_leaves_the_rows_and_the_next_run_deletes_them_first(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", engine.url.render_as_string(False))
    monkeypatch.setattr(settings, "SYNC_DATABASE_URL", postgres.as_role(engine, postgres.APP_ROLE))

    assert bench_search.main(["--chunks", "50", "--runs", "2", "--keep"]) == 0
    assert bench_search.main(["--chunks", "50", "--runs", "2"]) == 0

    assert "deleted 50 chunks an earlier run left" in capsys.readouterr().out
    with engine.connect() as connection:
        left = connection.scalar(
            text("SELECT count(*) FROM profile_chunks WHERE agency_id = :a"),
            {"a": bench_search.BENCH_AGENCY},
        )
    assert left == 0
