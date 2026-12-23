# SPDX-License-Identifier: Apache-2.0
"""What a set of files does to the readiness score, before anybody applies it.

The engine that scores a project scores the project as it would be, so the number a user sees beside the written files is
the number the next scan will show. It is information and not a gate: leaving something out that the score likes is the
user's decision to make, and the check that would go down is named so they make it knowingly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .index_evidence import IndexEvidence
from .readiness import ReadinessEngine, ReadinessResult


@dataclass(frozen=True, slots=True)
class ScoreChange:
    before: int
    after: int
    #: Checks that go up, and checks that go down, each as `(check id, points before, points after)`.
    gained: tuple[tuple[str, int, int], ...] = field(default=())
    lost: tuple[tuple[str, int, int], ...] = field(default=())

    def as_dict(self) -> dict[str, object]:
        def rows(checks: tuple[tuple[str, int, int], ...]) -> list[dict[str, object]]:
            return [{"id": i, "before": b, "after": a} for i, b, a in checks]

        return {"before": self.before, "after": self.after, "gained": rows(self.gained), "lost": rows(self.lost)}


def _score(paths: Sequence[str], bodies: Mapping[str, str], not_needed: Mapping[str, str]) -> ReadinessResult:
    return ReadinessEngine().evaluate(
        IndexEvidence(
            paths=tuple(sorted(paths)),
            contents={path.lower(): body for path, body in bodies.items()},
            not_needed=not_needed,
        )
    )


def score_change(
    files: Mapping[str, str],
    *,
    paths: Sequence[str],
    bodies: Mapping[str, str],
    not_needed: Mapping[str, str] | None = None,
) -> ScoreChange:
    """The score of the project (`paths` with their `bodies`) now, and with `files` written into it.

    `not_needed` holds the findings the plan has no use for, on both sides of the comparison.
    """
    before = _score(paths, bodies, not_needed or {})
    after = _score([*{*paths, *files}], {**bodies, **files}, not_needed or {})
    was = {check.id: check for check in before.checks}
    moved = [
        (check.id, was[check.id].points if check.id in was else 0, check.points)
        for check in after.checks
        if check.points != (was[check.id].points if check.id in was else 0)
    ]
    return ScoreChange(
        before=before.overall_score,
        after=after.overall_score,
        gained=tuple(row for row in moved if row[2] > row[1]),
        lost=tuple(row for row in moved if row[2] < row[1]),
    )
