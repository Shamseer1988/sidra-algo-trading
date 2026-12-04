"""The study registry: every research question asked, what it found, and whether its holdout is spent.

Most research so far ran as scripts on the research VM, with its
pre-registration and results in ``docs/research`` and its verdict nowhere the
app could show. This registry is the record the Research Lab reads, so the
question "has this already been tested?" has one answer, on a screen.

It is a file in the code, ``app/data/research_studies.json``, not a table:
a study is added in the same commit as its results document, reviewed with
it, and versioned with it. Nothing here runs a study or changes a setting.

The Lab's own pre-registered experiments (``research.experiment``) are listed
beside these by the route, so both kinds appear in one list.

Verdicts:

* **PASS** -- passed its pre-registered rule, holdout included.
* **CONSISTENT** -- the holdout did not contradict the selection result, but it
  is too weak to call an edge. Paper only.
* **PROMISING** -- passed selection; holdout not yet run.
* **FAIL** -- failed its pre-registered rule.
* **INCONCLUSIVE** -- the test could not answer the question (data too coarse).
* **FINDING** -- a measurement, not a strategy test (costs, replay fidelity).
* **OPEN** -- registered, not yet decided.

Holdout: ``none`` (the design had none), ``sealed`` (never opened, still
usable once), ``spent`` (opened; that rule may not be tested on it again).
"""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

STUDIES_FILE = Path(__file__).resolve().parents[1] / "data" / "research_studies.json"

Verdict = Literal["PASS", "CONSISTENT", "PROMISING", "FAIL", "INCONCLUSIVE", "FINDING", "OPEN"]
Holdout = Literal["none", "sealed", "spent"]
Desk = Literal["intraday", "swing", "portfolio", "fo"]


class StudyDoc(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    path: str = Field(min_length=1, max_length=200)


class Study(BaseModel):
    id: str = Field(min_length=3, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=3, max_length=160)
    decided_on: date
    desk: Desk
    question: str = Field(min_length=10)
    data: str = Field(min_length=3)
    result: str = Field(min_length=10)
    verdict: Verdict
    holdout: Holdout
    lesson: str = ""
    docs: list[StudyDoc] = Field(default_factory=list)
    source: Literal["script", "app"] = "script"


_ADAPTER = TypeAdapter(list[Study])


def parse(raw: str) -> list[Study]:
    """Validate a registry file's text; refuse duplicate ids. Newest first."""
    studies = _ADAPTER.validate_python(json.loads(raw))
    seen: set[str] = set()
    for study in studies:
        if study.id in seen:
            raise ValueError(f"Duplicate study id: {study.id}")
        seen.add(study.id)
    return sorted(studies, key=lambda study: (study.decided_on, study.id), reverse=True)


@lru_cache(maxsize=1)
def registry() -> tuple[Study, ...]:
    """The registry shipped with this build."""
    return tuple(parse(STUDIES_FILE.read_text(encoding="utf-8")))


EXPERIMENT_VERDICTS: dict[str, Verdict] = {"PASSED": "PASS", "FAILED": "FAIL"}


def from_experiment(row) -> Study:  # noqa: ANN001 - ResearchExperiment
    """A Research Lab experiment, in the registry's shape."""
    verdict: Verdict = EXPERIMENT_VERDICTS.get(row.verdict or "", "OPEN")
    holdout: Holdout = "spent" if row.holdout_used else "sealed"
    chosen = f" Chosen parameters: {row.chosen_parameters}." if row.chosen_parameters else ""
    return Study(
        id=f"lab-{row.id}",
        title=row.name,
        decided_on=(row.registered_at or row.created_at).date(),
        desk="intraday",
        question=f"Pre-registered in the Research Lab: {row.variants} variants, holdout must reach "
        f"{row.success_mean_r}R mean.",
        data=f"Selection {row.selection_start} - {row.selection_end}; holdout {row.holdout_start} - {row.holdout_end}",
        result=f"Status {row.status}.{chosen}",
        verdict=verdict,
        holdout=holdout,
        lesson="" if row.holdout_used else "Holdout not scored yet: Research Lab > Experiments.",
        source="app",
    )
