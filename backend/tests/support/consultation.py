# SPDX-License-Identifier: Apache-2.0
"""What a scripted model answers, in the shape a real one is held to."""

from __future__ import annotations

import json
from typing import Any

from src.core.plan_contract import TOPICS


def as_answered(consultation: dict[str, Any]) -> str:
    """A consultation the way a model has to write it: one entry for every topic."""
    topics = {
        topic: {
            "questions": [q for q in consultation["questions"] if q["topic"] == topic],
            "settled": next((s["decision"] for s in consultation["settled"] if s["topic"] == topic), ""),
        }
        for topic in TOPICS
    }
    return json.dumps({"understanding": consultation["understanding"], **topics})
