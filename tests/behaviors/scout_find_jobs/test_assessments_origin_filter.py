"""gigai-1i2 (0.4.1): ``GET /api/assessments?origin=`` narrows the stored list by where an assessment was started.

The Assessments page asks for ``origin=quick_assess`` so it no longer loads every job-page assessment it hides
(``jobModel.assessmentJobs`` drops the ``job_page`` ones). The page decides an item WITHOUT a stored origin
itself (``jobModel.isRunPosting``: a pasted-resume one is an assessment, otherwise it is a run posting when the
loaded run rows carry it), so ``origin=quick_assess`` keeps those too and the page's list stays the same.
``origin=job_page`` keeps only the job-page ones. No ``origin`` = every item, as before. An unknown value is a
422 ``bad_enum``, like ``verdict``.

Scaffolding (scripted binding, ollama-target config, in-process server) is shared with
``test_present_assess_api.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gigai.scout import quick_assess
from gigai.scout.find_jobs.api.openapi import ROUTES

from tests.behaviors.scout_find_jobs.test_present_assess_api import (  # noqa: F401 - fixtures
    _MATCH,
    _assert_error,
    _install_model,
    fx,
    ollama_config,
    running_server,
)

_QUICK = "Acme is hiring a Staff AI Engineer: 5+ years of Python in production. Remote within the US."
_JOB_PAGE = "Globex is hiring a Senior Platform Engineer: 5+ years of Python services. Remote within the US."
_NO_ORIGIN = "Initech is hiring a Staff Backend Engineer: 6+ years of Python. Remote within the US."


def _drop_origin(stored_path: str) -> None:
    """Rewrite a stored file the way a server before the field left it."""

    path = Path(stored_path)
    old = {key: value for key, value in json.loads(path.read_text(encoding="utf-8")).items() if key != "origin"}
    path.write_text(json.dumps(old, indent=2, sort_keys=True), encoding="utf-8")


def _three_items(client, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """One of each kind; returns {kind: job_identity}."""

    _install_model(monkeypatch, [_MATCH, _MATCH, _MATCH])
    identities: dict[str, str] = {}
    for kind, text, origin in (("quick", _QUICK, "quick_assess"), ("job_page", _JOB_PAGE, "job_page"), ("none", _NO_ORIGIN, "quick_assess")):
        response = client.post("/api/assess", json={"job": {"job_text": text}, "origin": origin})
        assert response.status_code == 200, response.text
        identities[kind] = response.json()["job"]["job_identity"]
        if kind == "none":
            _drop_origin(response.json()["stored_path"])
    return identities


def _listed(client, **params: str) -> list[dict]:
    response = client.get("/api/assessments", params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


@pytest.mark.usefixtures("ollama_config")
def test_origin_quick_assess_keeps_quick_and_origin_less_items_and_drops_job_page_ones(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _fx, _port = request.getfixturevalue("running_server")
    ids = _three_items(client, monkeypatch)
    everything = _listed(client)

    quick = _listed(client, origin="quick_assess")
    job_page = _listed(client, origin="job_page")

    # Unfiltered: every item, newest first, as before.
    assert {item["job"]["job_identity"] for item in everything} == set(ids.values())
    # The filtered lists are the unfiltered one's own items, in its order, with the same served keys
    # (job_state, red_flags, basis...): only the kept items are enriched, and the same way.
    assert quick == [item for item in everything if item.get("origin") != "job_page"]
    assert job_page == [item for item in everything if item.get("origin") == "job_page"]
    assert {item["job"]["job_identity"] for item in quick} == {ids["quick"], ids["none"]}
    assert [item["job"]["job_identity"] for item in job_page] == [ids["job_page"]]
    assert "origin" not in next(item for item in quick if item["job"]["job_identity"] == ids["none"])
    assert all("job_state" in item and "red_flags" in item for item in quick + job_page)


@pytest.mark.usefixtures("ollama_config")
def test_origin_combines_with_the_other_filters(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _fx, _port = request.getfixturevalue("running_server")
    ids = _three_items(client, monkeypatch)

    matched = _listed(client, origin="quick_assess", verdict="matched_above_threshold")
    pasted = _listed(client, origin="job_page", profile_id="ephemeral")

    assert {item["job"]["job_identity"] for item in matched} == {ids["quick"], ids["none"]}
    assert _listed(client, origin="quick_assess", verdict="not_a_match") == []
    assert pasted == []  # no pasted-resume assessment in this home


@pytest.mark.usefixtures("ollama_config")
def test_the_library_filter_matches_the_route(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    client, home, _port = request.getfixturevalue("running_server")
    ids = _three_items(client, monkeypatch)

    def listed(origin: str | None) -> set[str]:
        return {item.job.job_identity for item in quick_assess.list_quick_assessments(home.home_root, home.target, origin=origin)}

    assert listed(None) == set(ids.values())
    assert listed("quick_assess") == {ids["quick"], ids["none"]}
    assert listed("job_page") == {ids["job_page"]}


def test_an_unknown_origin_is_422_bad_enum(request: pytest.FixtureRequest) -> None:
    client, _fx, _port = request.getfixturevalue("running_server")

    for bad in ("run", "Job_Page", "pasted"):
        _assert_error(client.get("/api/assessments", params={"origin": bad}), status=422, code="bad_enum")


@pytest.mark.usefixtures("ollama_config")
def test_an_empty_origin_is_no_filter(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _home, _port = request.getfixturevalue("running_server")
    ids = _three_items(client, monkeypatch)

    everything = client.get("/api/assessments").json()["items"]
    empty = client.get("/api/assessments?origin=").json()["items"]

    assert {item["job"]["job_identity"] for item in empty} == set(ids.values())
    assert [item["job"]["job_identity"] for item in empty] == [item["job"]["job_identity"] for item in everything]


def test_the_openapi_route_names_the_origin_query() -> None:
    route = next(route for route in ROUTES if route.method == "GET" and route.path == "/api/assessments")
    origin = next(param for param in route.params if param.name == "origin")

    assert origin.where == "query" and not origin.required
    assert origin.enum == ("quick_assess", "job_page")
