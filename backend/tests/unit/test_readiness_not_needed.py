# SPDX-License-Identifier: Apache-2.0
"""The score of a project that is going somewhere: what its plan does not need cannot cost it points."""

from __future__ import annotations

from src.core.index_evidence import IndexEvidence
from src.core.plan_contract import waived_findings
from src.core.reachable_score import reachable_score
from src.core.readiness import ReadinessEngine
from src.core.score_change import score_change

SITE = ("index.html", "style.css")
KUBERNETES = {
    check.id: "It is served by a static host."
    for check in ReadinessEngine().evaluate(IndexEvidence(paths=SITE)).checks
    if check.category in {"orchestration", "iac"}
}


def _score(not_needed: dict[str, str]):  # type: ignore[no-untyped-def]
    return ReadinessEngine().evaluate(IndexEvidence(paths=SITE, not_needed=not_needed))


def test_a_category_nobody_needs_leaves_the_score_and_says_why() -> None:
    before, after = _score({}), _score(KUBERNETES)
    # 15 of env_config's and security's points were earned; without orchestration and iac they weigh more.
    assert after.overall_score > before.overall_score
    waived = [c for c in after.checks if not c.needed]
    assert {c.id for c in waived} == set(KUBERNETES)
    assert all(c.not_needed_because == "It is served by a static host." and not c.passed for c in waived)
    assert not any("kubernetes" in line.lower() for line in after.recommendations)
    reachable = {check for check, _ in reachable_score(after).fixable} | {
        u.check_id for u in reachable_score(after).unreachable
    }
    assert not reachable & set(KUBERNETES)


def test_what_is_there_counts_even_when_the_plan_does_not_need_it() -> None:
    evidence = IndexEvidence(
        paths=(*SITE, "docker-compose.yml"),
        contents={"docker-compose.yml": "services: {web: {image: nginx:1.29}}\n"},
        not_needed={"compose_file_present": "Nothing uses it."},
    )
    check = next(c for c in ReadinessEngine().evaluate(evidence).checks if c.id == "compose_file_present")
    assert check.passed and check.needed


def test_security_cannot_be_declared_unnecessary() -> None:
    left_out = [
        {"what": "Kubernetes", "because": "One container is enough.", "findings": ["helm_chart_present"]},
        {"what": "Secret scanning", "because": "Trust me.", "findings": ["secret_scanning_configured"]},
        {"what": "A queue", "because": "Nothing is asynchronous."},
    ]
    assert waived_findings(left_out) == {"helm_chart_present": "One container is enough."}


def test_the_score_after_writing_uses_the_same_decisions() -> None:
    plain = score_change({"nginx.conf": "events {}\n"}, paths=SITE, bodies={})
    decided = score_change({"nginx.conf": "events {}\n"}, paths=SITE, bodies={}, not_needed=KUBERNETES)
    assert decided.after == _score(KUBERNETES).overall_score > plain.after
