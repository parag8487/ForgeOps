# SPDX-License-Identifier: Apache-2.0
"""When a difference between two groups of deployments says something, and when it can be chance."""

from __future__ import annotations

import pytest
from src.learning.measure import more_than_chance

pytestmark = pytest.mark.mandatory


@pytest.mark.parametrize(
    ("good", "of", "good_without", "of_without", "expected"),
    [
        (7, 10, 5, 10, False),
        (9, 10, 7, 10, False),
        (45, 50, 25, 50, True),
        (18, 20, 6, 20, True),
        (25, 50, 45, 50, True),
        (0, 0, 5, 10, False),
        (3, 3, 0, 3, False),
        (10, 10, 10, 10, False),
    ],
)
def test_a_difference_has_to_be_larger_than_chance(
    good: int, of: int, good_without: int, of_without: int, expected: bool
) -> None:
    assert more_than_chance(good, of, good_without, of_without) is expected
