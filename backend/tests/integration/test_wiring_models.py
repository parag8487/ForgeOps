# SPDX-License-Identifier: Apache-2.0
"""What the real application answers with when it is asked for an AI model, before anybody has added a key."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from src.core.errors import ProblemException
from src.core.model_choice import choose_model, everyday_model, model_choices
from src.generation.references import ReferenceChecker

from .wiring import wires

pytestmark = [pytest.mark.asyncio, pytest.mark.mandatory]


@wires("artifact_model")
class TestTheModelsOfAFreshInstallation:
    async def test_no_key_is_said_and_no_local_model_answers_instead(self, production_app: FastAPI) -> None:
        with pytest.raises(ProblemException) as refused:
            choose_model(production_app.state, None)
        assert "Google Gemini" in (refused.value.problem.detail or "")
        assert everyday_model(production_app.state) is None, "incidents and the like report it instead of failing"

    async def test_every_model_on_offer_is_a_hosted_one(self, production_app: FastAPI) -> None:
        offered = model_choices(production_app.state)
        assert {c["provider"] for c in offered} == {"google"}
        assert not any(c["available"] for c in offered) and all(c["reason"] for c in offered)


@wires("reference_checker")
async def test_the_image_and_action_names_in_a_file_can_be_looked_up(production_app: FastAPI) -> None:
    assert isinstance(production_app.state.reference_checker, ReferenceChecker)
