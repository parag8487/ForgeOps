# SPDX-License-Identifier: Apache-2.0
"""A colleague says a thing once. Every pair here was really said by a model in the first live runs."""

import pytest
from src.engineer.watching import says_it_again

VAULT = "You need to add the DATABASE_URL, REDIS_URL, and SESSION_SECRET to the vault before we can deploy, as the application will crash without them."
SESSIONS = "Your application stores user sessions in memory, which will cause data loss if the API container restarts or scales. You should move session storage to Redis to ensure persistence."


@pytest.mark.parametrize(
    ("said", "again"),
    [
        (VAULT, "The API and worker will fail to start because they are missing the DATABASE_URL and REDIS_URL variables in the vault."),
        (VAULT, "You have set the SESSION_SECRET, but the API and worker also need DATABASE_URL and REDIS_URL defined in the vault to connect to their services."),
        (VAULT, "Now that the deployment is approved, you should add the required DATABASE_URL, REDIS_URL, and SESSION_SECRET to the vault so the services can start successfully."),
        (SESSIONS, "Your application stores user sessions in a local Map, which will be wiped every time the API container restarts. You should update src/server.js to use Redis for session storage to ensure they persist across deployments."),
    ],
)  # fmt: skip
def test_the_same_advice_in_other_words_is_recognised(said: str, again: str) -> None:
    assert says_it_again(again, ["Something else entirely.", said])


@pytest.mark.parametrize(
    "new",
    [
        SESSIONS,
        "The agent on your computer is paired, so now we can set up the deployment plan for Corner Shop.",
        "DATABASE_URL is stored as a plain variable in staging, so everybody who can open the page can read the password in it.",
        "Your deployment to staging failed because port 4100 is taken by another container.",
    ],
)
def test_new_advice_is_said(new: str) -> None:
    assert not says_it_again(
        new,
        [
            VAULT,
            "We have our deployment plan set, so let's run it on your computer using Docker Compose to start the API, worker, and databases.",
        ],
    )
