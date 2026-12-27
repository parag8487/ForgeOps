# SPDX-License-Identifier: Apache-2.0
"""Which repository somebody means by the words they use for it."""

from __future__ import annotations

import pytest
from src.core.repository_names import repository_meant

MINE = [
    "me/Portfolio",
    "me/Code_review_platform",
    "me/ForgeOps",
    "me/diet-diary",
    "me/chat-server",
    "me/chat-client",
    "work/recoverAI",
]


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("project code review platform", "me/Code_review_platform"),
        ("the code review platform prohect", "me/Code_review_platform"),
        ("code reveiw platfrom", "me/Code_review_platform"),
        ("me/project-code-review-platform", "me/Code_review_platform"),
        ("code_review_platform", "me/Code_review_platform"),
        ("https://github.com/me/ForgeOps.git", "me/ForgeOps"),
        ("forge ops", "me/ForgeOps"),
        ("my portfolio project", "me/Portfolio"),
        ("diet diary app", "me/diet-diary"),
        ("recover ai", "work/recoverAI"),
        ("coderevew platform", "me/Code_review_platform"),
        ("codereviewplatfrm", "me/Code_review_platform"),
        ("forgops", "me/ForgeOps"),
        ("diet dairy", "me/diet-diary"),
    ],
)
def test_the_words_somebody_uses_lead_to_the_one_they_mean(said: str, meant: str) -> None:
    assert repository_meant(said, MINE).one == meant


def test_when_it_is_not_certain_all_that_fit_are_named_and_none_is_chosen() -> None:
    def possible(said: str, *more: str) -> tuple[str, ...]:
        found = repository_meant(said, [*MINE, *more])
        assert found.one == "", f"{said} was taken for {found.one}"
        return found.possible

    assert possible("the chat project") == ("me/chat-server", "me/chat-client")
    assert possible("weather station") == () and possible("my project on github") == ()
    assert possible("portfolio", "work/portfolio") == ("me/Portfolio", "work/portfolio")
    # The only one that comes near is still not the one: this was once taken as certain.
    assert repository_meant("the review", ["me/inbox-review-tool"]).one == ""
    assert repository_meant("work/portfolio", [*MINE, "work/portfolio"]).one == "work/portfolio"


def test_the_right_one_of_two_with_nearly_one_name() -> None:
    both = ["me/forgeops-test", "me/ForgeOps", "me/testing-code-review-platform", "me/Code_review_platform"]
    assert repository_meant("forgops", both).one == "me/ForgeOps"
    assert repository_meant("forgeops test", both).one == "me/forgeops-test"
    assert repository_meant("cod review platfom", both).one == "me/Code_review_platform"
    assert repository_meant("testing code review platfrom", both).one == "me/testing-code-review-platform"
