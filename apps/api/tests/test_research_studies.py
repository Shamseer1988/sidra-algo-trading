"""The study registry: the record of every research question, shown in Research Lab > Studies.

The claims: the registry shipped with the code is valid, has unique ids and is
newest first; a malformed entry is refused rather than shown; the route lists
the registry and the Lab's own experiments together; and an experiment's
holdout state is reported truthfully.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.routes import research as routes
from app.db.session import SessionLocal
from app.services import research_studies

ENTRY = {
    "id": "example-2026-12-04",
    "title": "Example study",
    "decided_on": "2026-12-04",
    "desk": "intraday",
    "question": "Does the example work after costs?",
    "data": "Some shares",
    "result": "It did not work after costs.",
    "verdict": "FAIL",
    "holdout": "sealed",
}


def test_the_shipped_registry_is_valid_unique_and_newest_first():
    studies = research_studies.registry()
    assert len(studies) >= 20
    assert len({study.id for study in studies}) == len(studies)
    dates = [study.decided_on for study in studies]
    assert dates == sorted(dates, reverse=True)
    assert all(study.source == "script" for study in studies)


def test_a_spent_holdout_is_recorded_for_the_rules_that_used_one():
    spent = {study.id for study in research_studies.registry() if study.holdout == "spent"}
    assert {"results-day-orb-2026-12-01", "overnight-tom-2026-12-01", "portfolio-desk-2026-12-02"} <= spent


def test_a_duplicate_id_is_refused():
    with pytest.raises(ValueError, match="Duplicate study id"):
        research_studies.parse(json.dumps([ENTRY, ENTRY]))


@pytest.mark.parametrize(("field", "value"), [("verdict", "MAYBE"), ("holdout", "open"), ("id", "Has Spaces")])
def test_a_malformed_entry_is_refused(field, value):
    with pytest.raises(ValidationError):
        research_studies.parse(json.dumps([{**ENTRY, field: value}]))


def _experiment(**overrides):
    row = SimpleNamespace(
        id=uuid4(),
        name="rs-pullback-watchlist33-v1",
        verdict=None,
        holdout_used=False,
        chosen_parameters={"score": 71},
        registered_at=datetime(2026, 11, 28, 10, tzinfo=UTC),
        created_at=datetime(2026, 11, 28, 9, tzinfo=UTC),
        variants=12,
        success_mean_r=Decimal("0.1000"),
        selection_start=date(2022, 1, 1),
        selection_end=date(2025, 6, 30),
        holdout_start=date(2025, 7, 1),
        holdout_end=date(2026, 11, 26),
        status="SELECTED",
    )
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


def test_an_unscored_lab_experiment_is_open_with_its_holdout_sealed():
    study = research_studies.from_experiment(_experiment())
    assert study.source == "app" and study.verdict == "OPEN" and study.holdout == "sealed"
    assert study.decided_on == date(2026, 11, 28)
    assert "Holdout not scored yet" in study.lesson


def test_a_scored_lab_experiment_reports_its_verdict_and_spent_holdout():
    study = research_studies.from_experiment(_experiment(verdict="PASSED", holdout_used=True, status="HOLDOUT_SCORED"))
    assert study.verdict == "PASS" and study.holdout == "spent" and study.lesson == ""


async def test_the_route_lists_the_registry():
    async with SessionLocal() as session:
        listed = await routes.list_studies(SimpleNamespace(id=None), session)
    ids = {study.id for study in listed}
    assert {study.id for study in research_studies.registry()} <= ids
    dates = [study.decided_on for study in listed]
    assert dates == sorted(dates, reverse=True)
