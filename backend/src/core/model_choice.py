# SPDX-License-Identifier: Apache-2.0
"""Which model a request gets: the one the user picked and no other, or the first hosted default that can answer.

A self-hosted model is used only by an installation that empties `GENERATION_DEFAULT_ENDPOINTS`. It is never what a
missing API key falls back to, because a small local model answering in place of the chosen one looks like the product
being bad at its job.
"""

from __future__ import annotations

from typing import Any, cast

from .errors import ProblemException
from .model_port import ArtifactModelPort


def _ids(settings: Any, name: str) -> list[str]:
    return [part.strip() for part in str(getattr(settings, name, "") or "").split(",") if part.strip()]


def _refusal(title: str, detail: str) -> ProblemException:
    return ProblemException(status=422, type_suffix="model-unavailable", title=title, detail=detail)


def choose_model(state: Any, endpoint_id: str | None) -> ArtifactModelPort:
    """The model for one request. Raises the 422 the page shows beside the selector when there is none."""
    base = getattr(state, "artifact_model", None)
    if base is None:
        raise _refusal(
            "No AI model is configured", "This installation has no model routing, so nothing can be generated."
        )
    if not hasattr(base, "endpoint_choices"):
        # A port with nothing to choose between, which is what an embedding application or a test composes.
        if endpoint_id is not None:
            raise _refusal(
                "Model selection is not available", "This installation offers one model, so none can be selected."
            )
        return cast("ArtifactModelPort", base)
    settings = state.settings
    if endpoint_id is not None:
        allowed = _ids(settings, "generation_selectable_endpoints")
        choice = {c["endpoint_id"]: c for c in base.endpoint_choices(allowed)}.get(endpoint_id)
        if endpoint_id not in allowed or choice is None:
            raise _refusal(
                "Unsupported model",
                f"'{endpoint_id}' is not a model that can be selected. Selectable: {', '.join(allowed) or 'none'}.",
            )
        if not choice["available"]:
            raise _refusal(
                "Selected model is not configured",
                f"'{endpoint_id}' cannot be called: {choice['reason'] or 'it is unavailable'}. Set it up on the Models page, or select another model.",
            )
        return cast("ArtifactModelPort", base.pinned_to(endpoint_id))

    defaults = _ids(settings, "generation_default_endpoints")
    if not defaults:
        return cast("ArtifactModelPort", base)
    choices = {c["endpoint_id"]: c for c in base.endpoint_choices(defaults)}
    ready = [e for e in defaults if e in choices and choices[e]["available"]]
    if not ready:
        reason = next(
            (c["reason"] for e, c in choices.items() if e is not None and c["reason"]), "it is not configured"
        )
        raise _refusal(
            "No AI model is ready",
            f"The AI model cannot be called: {reason}. Add a Google Gemini API key on the Models page and try again.",
        )
    return cast("ArtifactModelPort", base.first_available(ready))


def everyday_model(state: Any) -> ArtifactModelPort | None:
    """The model for work nobody chose one for: a remark, explaining an incident, answering from the documents.

    Small ones of their own, so that this work never uses up the allowance a plan needs. None when none is ready, which
    those features report instead of failing.
    """
    base = getattr(state, "artifact_model", None)
    if base is not None and hasattr(base, "endpoint_choices"):
        wanted = _ids(state.settings, "everyday_endpoints")
        choices = {c["endpoint_id"]: c for c in base.endpoint_choices(wanted)}
        if ready := [e for e in wanted if e in choices and choices[e]["available"]]:
            return cast("ArtifactModelPort", base.first_available(ready))
    try:
        return choose_model(state, None)
    except ProblemException:
        return None


def question_model(state: Any) -> ArtifactModelPort:
    """The model for a question somebody waits for. The same models in an order of their own, and with less patience."""
    base = getattr(state, "artifact_model", None)
    usual = _ids(state.settings, "generation_default_endpoints") if base is not None else []
    if usual and hasattr(base, "endpoint_choices"):
        wanted = _ids(state.settings, "question_endpoints") or usual
        choices = {c["endpoint_id"]: c for c in base.endpoint_choices(wanted)}
        if ready := [e for e in wanted if e in choices and choices[e]["available"]]:
            return cast("ArtifactModelPort", base.first_available(ready, for_a_question=True))
    return choose_model(state, None)


def model_choices(state: Any) -> list[dict[str, Any]]:
    """What the selector offers. An unconfigured model is listed with its reason rather than left out."""
    base = getattr(state, "artifact_model", None)
    if base is None or not hasattr(base, "endpoint_choices"):
        return []
    settings = state.settings
    choices = base.endpoint_choices(_ids(settings, "generation_selectable_endpoints"))
    defaults = _ids(settings, "generation_default_endpoints")
    if not defaults:
        return list(choices)
    hosted = [c for c in base.endpoint_choices(defaults) if c["endpoint_id"] is not None]
    ready = [c for c in hosted if c["available"]]
    automatic = {
        **(ready or hosted or [{"provider": "none", "protocol": None}])[0],
        "endpoint_id": None,
        "model": " or ".join(c["model"] for c in (ready or hosted)[:3]) or "none",
        "available": bool(ready),
        "reason": None
        if ready
        else next((c["reason"] for c in hosted if c["reason"]), "no hosted model is configured"),
        "default": True,
    }
    return [automatic, *(c for c in choices if c["endpoint_id"] is not None)]
