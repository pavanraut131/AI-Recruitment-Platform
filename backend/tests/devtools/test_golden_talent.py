"""The search golden set (E6-05): the generator (``golden_data``), the metrics and the report
(``eval_search``), and the loader's refusals, batching and waiting (``golden_talent``). The
whole run on a database is ``tests/talent/test_search_quality.py``."""

from __future__ import annotations

import math
import re
from collections.abc import Callable

import httpx
import pytest

from app.devtools import eval_search, golden_data, golden_talent
from app.devtools.golden_data import GoldenQuery, Need
from app.devtools.seed_demo import ApiSession, DemoFailed
from app.modules.ai.fake import SKILL_VOCABULARY, FakeAIService
from app.platform.config import settings

API = "http://api.test/api/v2"
GOLDEN = golden_data.build()


# ── The generator ────────────────────────────────────────────
def test_the_set_is_deterministic_and_the_size_the_spec_asks() -> None:
    again = golden_data.build()
    assert again.people == GOLDEN.people
    assert [golden_data.resume_text(p) for p in again.people] == [
        golden_data.resume_text(p) for p in GOLDEN.people
    ]
    assert golden_data.build(seed=1).people != GOLDEN.people
    assert len(GOLDEN.people) == 144  # "about 150"
    assert len(GOLDEN.by_email) == len(GOLDEN.people)  # emails are unique
    assert len(GOLDEN.queries) == 40
    assert len({q.key for q in GOLDEN.queries}) == 40
    # A third are paraphrases.
    assert sum(q.kind == "paraphrase" for q in GOLDEN.queries) == 13


def test_every_query_has_fully_relevant_people() -> None:
    for query in GOLDEN.queries:
        grades = GOLDEN.grades(query)
        assert any(g == 2 for g in grades.values()), query.key


def test_each_domain_is_written_three_ways() -> None:
    """Per (domain, role) one resume names the domain and two use synonyms, so a query that
    names it finds a third of the People by words."""
    for domain in golden_data.DOMAINS:
        assert domain.key.split()[0] in domain.phrases[0] or domain.key == "retail"
        for synonym in domain.phrases[1:]:
            assert domain.key not in synonym
        for role in golden_data.ROLES:
            people = [
                p
                for p in GOLDEN.people
                if p.role == role.key and p.jobs[0].phrase in domain.phrases
            ]
            assert sorted(p.phrasing for p in people) == [0, 1, 2]
            assert sorted(p.seniority for p in people) == ["junior", "mid", "senior"]


def test_paraphrases_use_no_word_of_what_they_describe() -> None:
    """No word of the domain's resume phrasings, nor of the role's title: only meaning finds
    the People (word search scores 0 on paraphrases, test_search_quality)."""
    for query in GOLDEN.queries:
        if query.kind != "paraphrase":
            continue
        words = set(re.findall(r"[a-z]+", query.text.lower()))
        for need in query.needs:
            if need.kind == "domain":
                (domain,) = [d for d in golden_data.DOMAINS if d.key == need.value]
                used = {w for phrase in domain.phrases for w in phrase.split()}
            else:
                (role,) = [r for r in golden_data.ROLES if r.key == need.value]
                used = set(role.title.lower().split())
            assert not words & used, (query.key, words & used)


def test_grades_by_construction() -> None:
    query = GoldenQuery("t", "senior payments backend", "words",
                        (Need("role", "backend"), Need("domain", "payments")))  # fmt: skip
    for person in GOLDEN.people:
        role, domain = person.role == "backend", "payments" in person.domains
        assert golden_data.grade(query, person) == (2 if role and domain else int(role or domain))


def test_the_fake_extraction_keeps_the_facts() -> None:
    fake = FakeAIService()
    for person in GOLDEN.people:
        result = fake.extract_profile(golden_data.resume_text(person))
        assert result.name == person.name
        assert result.email == person.email
        assert result.phone is None  # no date range read as a phone
        assert set(person.skills) <= set(result.skills)
        assert set(person.skills) <= set(SKILL_VOCABULARY)
        assert result.years_of_experience == person.years
        roles = [entry["role"] for entry in result.work_experience]
        assert [job.line() for job in person.jobs] == roles


def test_the_resume_pdf_is_a_pdf() -> None:
    pdf = golden_data.resume_pdf(GOLDEN.people[0])
    assert pdf.startswith(b"%PDF-")
    assert golden_data.resume_filename(GOLDEN.people[0]).endswith("_Resume.pdf")


# ── The metrics ──────────────────────────────────────────────
GRADES = {"a": 2, "b": 2, "c": 1}


def test_recall_counts_the_fully_relevant_out_of_at_most_k() -> None:
    assert eval_search.recall_at(["a", "x", "b"], GRADES) == 1.0
    assert eval_search.recall_at(["c", "a"], GRADES) == 0.5
    many = {str(i): 2 for i in range(30)}
    assert eval_search.recall_at([str(i) for i in range(10)], many) == 1.0
    with pytest.raises(ValueError):
        eval_search.recall_at(["a"], {"c": 1})


def test_mrr_is_the_first_fully_relevant_rank() -> None:
    assert eval_search.reciprocal_rank(["x", "c", "b"], GRADES) == pytest.approx(1 / 3)
    assert eval_search.reciprocal_rank(["x"] * 10 + ["a"], GRADES) == 0.0


def test_ndcg_against_the_ideal_order() -> None:
    assert eval_search.ndcg_at(["a", "b", "c"], GRADES) == pytest.approx(1.0)
    ideal = 3 + 3 / math.log2(3) + 1 / 2
    assert eval_search.ndcg_at(["c", "x", "a"], GRADES) == pytest.approx((1 + 3 / 2) / ideal)
    assert eval_search.ndcg_at([], GRADES) == 0.0


def _data(value: float) -> dict[str, object]:
    return {
        "embedding_model": "m",
        "k": 10,
        "people": 1,
        "queries": 1,
        "results": {"hybrid/max": {"all": {"recall@10": value, "mrr": 1.0, "ndcg@10": 1.0}}},
        "per_query": {},
    }


def test_regressions_beyond_the_tolerance() -> None:
    assert eval_search.regressions(_data(0.8), _data(0.8)) == []
    assert eval_search.regressions(_data(0.7995), _data(0.8)) == []
    assert eval_search.regressions(_data(0.79), _data(0.8)) == [
        "hybrid/max all recall@10: 0.7900 < baseline 0.8000"
    ]
    missing = {**_data(0.8), "results": {}}
    assert eval_search.regressions(missing, _data(0.8))[0].endswith("missing (baseline 0.8000)")
    assert "per_query" not in eval_search.baseline_of(_data(0.8))


def test_the_table() -> None:
    table = eval_search.table(_data(0.8))
    assert "embedding model `m`" in table
    assert "| hybrid/max | 0.800 | 1.000 | 1.000 |" in table


def test_the_report_has_means_per_kind_and_per_query() -> None:
    query = GOLDEN.queries[0]
    grades = GOLDEN.grades(query)
    full = [e for e, g in grades.items() if g == 2]
    best_first = sorted(grades, key=lambda e: -grades[e])  # the ideal order
    ranked = {
        eval_search.variant(m, s): best_first
        for m in eval_search.METHODS
        for s in eval_search.SCORINGS
    }
    data = eval_search.report(GOLDEN, [eval_search.Run(query, ranked)], model="m")
    assert data["results"]["hybrid/max"]["all"] == {"recall@10": 1.0, "mrr": 1.0, "ndcg@10": 1.0}
    assert set(data["results"]["text/max"]) == {"all", query.kind}
    assert data["per_query"][query.key]["fully_relevant"] == len(full)


# ── Refusals ─────────────────────────────────────────────────
def test_both_commands_refuse_where_they_should(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "AI_PROVIDER", "fake")
    assert eval_search.main(["--expect-provider", "gemini"]) == 1
    assert "AI_PROVIDER=fake, not gemini" in capsys.readouterr().err

    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(golden_talent.GoldenRefused, match="production"):
        golden_talent.ensure_not_production()
    assert golden_talent.main([]) == 1
    assert "APP_ENV=production" in capsys.readouterr().out


# ── Uploading and waiting (a mock API) ───────────────────────
def _loader(
    api: Callable[[httpx.Request], httpx.Response], timeout: float = 60
) -> golden_talent.GoldenLoader:
    http = httpx.Client(base_url=f"{API}/", transport=httpx.MockTransport(api))
    session = ApiSession("owner@golden.example", http, csrf_token="tok")
    return golden_talent.GoldenLoader(session, GOLDEN, timeout)


def test_uploads_go_in_batches_of_the_upload_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MAX_FILES_PER_BATCH", 50)
    batches: list[int] = []

    def api(request: httpx.Request) -> httpx.Response:
        batches.append(request.content.count(b'name="files"'))
        return httpx.Response(202, json={"accepted": [], "rejected": []})

    _loader(api).upload("c1")
    assert batches == [50, 50, 44]


def test_a_rejected_upload_stops_the_load() -> None:
    def api(request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json={"accepted": [], "rejected": [{"filename": "x.pdf"}]})

    with pytest.raises(DemoFailed, match="uploads rejected"):
        _loader(api).upload("c1")


def _counting(
    counts: Callable[[list[str]], int], calls: list[str]
) -> Callable[..., httpx.Response]:
    def api(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/resumes"):
            total = counts(request.url.params.get_list("status"))
            return httpx.Response(200, json={"items": [], "total": total})
        return httpx.Response(200, json={"queued": 1})

    return api


def test_waiting_retries_failed_resumes_then_gives_up() -> None:
    calls: list[str] = []
    loader = _loader(_counting(lambda statuses: 1 if "failed" in statuses else 0, calls))
    with pytest.raises(DemoFailed, match="1 resumes failed after 2 retries"):
        loader.wait_for_resumes("c1")
    assert calls.count("POST /api/v2/campaigns/c1/resumes/retry-failed") == 2


def test_waiting_times_out_and_returns_when_done() -> None:
    calls: list[str] = []
    pending = _loader(_counting(lambda s: 3 if "pending" in s else 0, calls), timeout=-1)
    with pytest.raises(DemoFailed, match="timed out with 3 resumes"):
        pending.wait_for_resumes("c1")
    _loader(_counting(lambda s: 0, calls)).wait_for_resumes("c1")


def test_the_campaign_and_client_are_found_or_created() -> None:
    created: list[str] = []

    def api(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v2/")
        if request.method == "POST":
            created.append(path)
            return httpx.Response(201, json={"id": f"new-{path}"})
        if path == "campaigns":
            items = [{"id": "c9", "title": golden_data.CAMPAIGN_TITLE}]
            return httpx.Response(200, json={"items": items, "total": 1})
        return httpx.Response(200, json={"items": [], "total": 0})

    loader = _loader(api)
    assert loader.campaign_id() == "c9"
    assert loader.create_campaign() == "new-campaigns"
    assert created == ["clients", "campaigns"]


def test_quota_errors_are_waited_out_then_raised() -> None:
    from app.modules.ai.service import AIQuotaExceeded

    waits: list[float] = []
    calls = iter([AIQuotaExceeded("429", retry_after=7), AIQuotaExceeded("429"), "done"])

    def call() -> str:
        result = next(calls)
        if isinstance(result, Exception):
            raise result
        return result

    assert golden_talent.with_quota_retries(call, sleep=waits.append) == "done"
    assert waits == [7, 60.0]  # the provider's delay, else a minute

    def always() -> str:
        raise AIQuotaExceeded("429", retry_after=1)

    with pytest.raises(AIQuotaExceeded):
        golden_talent.with_quota_retries(always, sleep=waits.append)
    assert len(waits) == 2 + golden_talent.QUOTA_RETRIES


def test_the_scoring_eval_can_add_a_phone_and_links_to_a_resume() -> None:
    """``contact=True`` (the scoring eval, E7-09) adds a fictional phone number and links after
    the email; the golden set the search eval loads has neither."""
    person = GOLDEN.people[0]
    lines = golden_data.resume_lines(person, contact=True)
    assert lines[2] == golden_data.phone(person)
    assert lines[2].startswith("+44 7700 900")
    assert lines[3] == " | ".join(golden_data.links(person))
    assert golden_data.resume_lines(person) == [lines[0], lines[1], *lines[4:]]
    assert f"({golden_data.graduation_year(person)})" in person.education
