# SPDX-License-Identifier: Apache-2.0
"""An answer somebody typed instead of pressing one of the buttons.

Nobody should have to choose from a list that does not have what they mean. What was typed is read as what was asked for: a
repository, a project, a folder, places. Only when that gives nothing a model is asked which of the buttons it comes to, and when
that gives nothing either, the question is put again and says what was not understood. Nothing is taken on a guess.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any, Final

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.folders import BEGINS, folder_in, look
from ..core.model_choice import question_model
from ..core.places import places_said
from ..core.repository_names import address_said, comes_from_github, repositories_said, repository_meant
from ..core.structured_output import ask_structured
from .catalogue import CATALOGUE
from .jobs import Job

logger = logging.getLogger(__name__)

_FULL_NAME: Final = re.compile(r"^[A-Za-z0-9][\w.-]*/[\w.-]+$")
#: These are about something that cannot be undone or costs money. They are agreed to in so many words, or not at all.
_ONLY_IN_SO_MANY_WORDS: Final = frozenset({"care", "live", "after", "mine"})
_YES: Final = re.compile(r"^(?:yes|y|yeah|yep|ok|okay|sure|haan?|ji|go on|do it)[.! ]*$", re.I)
_STOP: Final = re.compile(r"^(?:stop|cancel|no,? stop|abort|ruko|band karo)[.! ]*$", re.I)


class _Choice(BaseModel):
    number: int = Field(
        ge=0, le=20, description="The number of the option that is meant, or 0 when none is clearly meant."
    )


async def in_their_words(state: Any, session: AsyncSession, job: Job, said: str, *, names: Sequence[str] = ()) -> str:
    """The word that stands for what was typed. Empty when the step itself now knows more, or has to ask once more."""
    step = job.step
    if step is None or not (key := step.get("asking")):
        return ""
    offered = [(str(word), str(label)) for word, label in step.get("offered") or []]
    if _STOP.match(said):
        return "stop"
    plain = said.strip().strip("\"'").casefold()
    if exact := next((word for word, label in offered if plain in (label.casefold(), word.casefold())), None):
        return exact
    kept = step["kept"]
    if key in _ONLY_IN_SO_MANY_WORDS:
        if _YES.match(said) and offered:
            return offered[0][0]
        kept["puzzled"] = said[:120]
        return ""
    if key == "repository" and _repository(step, said, names):
        return ""
    if key == "project":
        if comes_from_github(said) or _FULL_NAME.match(said) or address_said(said):
            step["args"] = {**step["args"], "project": address_said(said) or said}
            return "github"
        step["args"] = {**step["args"], "project": said[:120]}
        if comes_from_github(job.question) and repository_meant(said, names).possible:
            return "github"
        return ""
    if key == "folder":
        return _folder(step, said)
    if key == "where" and (places := places_said(said)):
        return "+".join(places)
    if chosen := await _which_button(state, session, said, offered):
        return chosen
    kept["puzzled"] = said[:120]
    return ""


def _repository(step: dict[str, Any], said: str, names: Sequence[str]) -> bool:
    kept = step["kept"]
    address = address_said(said) or (said if _FULL_NAME.match(said) else "")
    near = repository_meant(said, names)
    meant = near if near.possible else repositories_said(said, names)
    one = next((name for name in names if name.lower() == address.lower()), address) if address else meant.one
    if not one and not names:
        one = re.sub(r"\s+", "-", said.strip())  # the list could not be read, so the name is taken as it was typed
    if one:
        for old in ("repositories", "why", "some_fit"):
            kept.pop(old, None)
        kept["looked"] = True
        step["args"] = {**step["args"], "repository": one}
        step["label"] = CATALOGUE["add_project"].called(step["args"])
    elif meant.possible:
        kept["repositories"] = list(meant.possible)
        kept["why"] = f"More than one of your repositories could be '{said[:80]}'. Which one is it?"
    else:
        kept["repositories"] = list(dict.fromkeys([*(kept.get("repositories") or []), *names]))[:8]
        kept["why"] = (
            f"None of your repositories on GitHub is called '{said[:80]}' or nearly so. Choose one of these, or type its name once more."
        )
    return True


def _folder(step: dict[str, Any], said: str) -> str:
    kept = step["kept"]
    if BEGINS.search(said):
        found = folder_in(said)
        path, there, alike = (found.path, found.there, found.alike) if found else (said, False, ())
    else:
        # Only its name: it is looked for where the other one was to be.
        beside = re.sub(r"[\\/][^\\/]+$", "", str((kept.get("missing_folder") or {}).get("path") or ""))
        there, path, alike = look(f"{beside}\\{said.strip()}") if beside else (False, said, ())
    step["args"] = {**step["args"], "folder": path}
    step["label"] = CATALOGUE["add_project"].called(step["args"])
    if there is False:
        kept["missing_folder"] = {"path": path, "alike": list(alike)}
    else:
        kept.pop("missing_folder", None)
    return ""


async def _which_button(state: Any, session: AsyncSession, said: str, offered: Sequence[tuple[str, str]]) -> str:
    buttons = [one for one in offered if one[0] != "stop"]
    if not buttons:
        return ""
    listed = "\n".join(f"{n}. {label}" for n, (_, label) in enumerate(buttons, start=1))
    try:
        answer = await ask_structured(
            question_model(state),
            instruction=f"Somebody was asked to choose one of these:\n{listed}\n\nThey typed: {said}\n\nWhich one do they mean? "
            "Give its number. Give 0 when it is not clear, or when they mean something that is not in the list.",
            schema=_Choice,
            attempts=1,
        )
    except Exception as error:  # noqa: BLE001 - without an answer they are asked once more
        logger.info("engineer: what was typed could not be read: %s", type(error).__name__)
        return ""
    number = answer.value.number if answer.value is not None else 0
    return buttons[number - 1][0] if 0 < number <= len(buttons) else ""


__all__ = ["in_their_words"]
