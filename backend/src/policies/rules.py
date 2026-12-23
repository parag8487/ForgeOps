# SPDX-License-Identifier: Apache-2.0
"""The rules an organisation writes itself, in the OPA that decides.

Each is a module with a package of its own, named by what it says. Two organisations with the same rule share a module, and
a rule that was edited is another one, so nothing here can be out of date. OPA keeps them in memory only: one that it has
forgotten is loaded again when a decision needs it.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any, Final

import httpx

from ..core.rule_port import ANSWERS, CHANGES, InvalidRuleError, RuleAnswer, RulesUnavailableError, Situation
from .opa import governance_input, name_of

logger = logging.getLogger(__name__)

_PACKAGE: Final = re.compile(r"^[ \t]*package[ \t]+[^\s#]+", re.MULTILINE)

#: What a rule may not use: it would reach out of OPA, tell something about the server, or answer differently each time.
_NOT_IN_A_RULE: Final = {
    "http.send": "It must not call anything over the network.",
    "net.lookup_ip_addr": "It must not call anything over the network.",
    "opa.runtime": "It must not read how the server is set up.",
    "rand.intn": "Its answer must not depend on chance.",
    "uuid.rfc4122": "Its answer must not depend on chance.",
    "time.now_ns": "Use input.now_rfc3339, the moment the question is about.",
}

#: Asked before a rule is kept, so that none can block everything by staying silent about something.
_EVERY_CHANGE: Final = tuple(
    Situation(operation, environment, "2026-01-05T10:00:00Z", files)
    for operation in CHANGES
    for environment in (None, "production")
    for files in (((), (("README.md", "update"),)) if operation.startswith("changeset.") else ((),))
)


class RuleBook:
    """Satisfies `core.rule_port.RuleBookPort`."""

    def __init__(self, *, opa_url: str, http: httpx.AsyncClient) -> None:
        self._url = opa_url.rstrip("/")
        self._http = http
        self._loaded: set[str] = set()

    async def load(self, texts: Iterable[str], *, again: bool = False) -> None:
        """Have them all in OPA. One that cannot be a rule is left out, and a decision then finds that it gives no answer."""
        for text in texts:
            name = name_of(text)
            if name in self._loaded and not again:
                continue
            try:
                await self._put(name, text)
            except InvalidRuleError as error:
                logger.warning("policies: a stored rule cannot be used: %s", error)
                continue
            self._loaded.add(name)

    async def check(self, text: str) -> None:
        for situation, answer in zip(_EVERY_CHANGE, await self.try_out(text, _EVERY_CHANGE), strict=True):
            if answer.decision is None:
                where = f" in {situation.environment}" if situation.environment else ""
                raise InvalidRuleError(
                    f"It has no answer when {CHANGES[situation.operation]}{where}. "
                    'Give it one for everything else, for example: default decision := "allow"'
                )

    async def try_out(self, text: str, situations: Sequence[Situation]) -> list[RuleAnswer]:
        async with self._trial(text) as name:
            answers = []
            for situation in situations:
                said = await self._call(
                    "POST", f"/v1/data/forgeops/rules/{name}", json={"input": governance_input(situation.payload())}
                )
                document = said.json().get("result") or {}
                decision, reason = document.get("decision"), document.get("reason")
                if decision is not None and decision not in ANSWERS:
                    raise InvalidRuleError(f"Its decision is {decision!r}. It must be one of: {', '.join(ANSWERS)}.")
                answers.append(RuleAnswer(decision, reason if isinstance(reason, str) else ""))
            return answers

    @asynccontextmanager
    async def _trial(self, text: str) -> AsyncIterator[str]:
        """The rule under a name that nobody else asks for, gone again afterwards."""
        name = f"t{uuid.uuid4().hex}"
        await self._put(name, text)
        try:
            yield name
        finally:
            with suppress(RulesUnavailableError):
                await self._call("DELETE", f"/v1/policies/{name}")

    async def _put(self, name: str, text: str) -> None:
        package = f"package forgeops.rules.{name}"
        named, own = _PACKAGE.subn(package, text, count=1)
        module = named if own else f"{package}\n{text}"
        answer = await self._call("PUT", f"/v1/policies/{name}", content=module.encode(), refused=True)
        if answer.status_code == 400:
            said = _complaint(answer.json(), first_line=0 if own else 1)
            raise InvalidRuleError(said.replace(f"data.forgeops.rules.{name}.", ""))
        syntax = (await self._call("GET", f"/v1/policies/{name}")).json()["result"]["ast"]
        for used in _references(syntax):
            outside = used.startswith("data.") and not used.startswith(f"data.forgeops.rules.{name}")
            if outside or used in _NOT_IN_A_RULE:
                await self._call("DELETE", f"/v1/policies/{name}")
                why = "A rule sees only `input`." if outside else _NOT_IN_A_RULE[used]
                raise InvalidRuleError(f"It uses {used}. {why}")

    async def _call(self, method: str, path: str, *, refused: bool = False, **request: Any) -> httpx.Response:
        try:
            answer = await self._http.request(method, f"{self._url}{path}", **request)
            if not (refused and answer.status_code == 400):
                answer.raise_for_status()
        except httpx.HTTPError as error:
            raise RulesUnavailableError(f"OPA at {self._url} did not answer: {error}") from error
        return answer


def _complaint(answer: dict[str, Any], *, first_line: int) -> str:
    """OPA's own words, with the line the author sees."""
    said = []
    for error in answer.get("errors") or []:
        line = (error.get("location") or {}).get("row")
        where = f"Line {line - first_line}: " if isinstance(line, int) else ""
        said.append(f"{where}{error.get('message')}")
    return "\n".join(said[:5]) or str(answer.get("message") or "OPA does not accept it.")


def _references(node: Any) -> Iterator[str]:
    """Everything a module refers to, as `a.b.c`, except its own name."""
    if isinstance(node, dict):
        if node.get("type") == "ref" and isinstance(node.get("value"), list):
            yield ".".join(str(part.get("value")) for part in node["value"])
        for key, value in node.items():
            if key != "package":
                yield from _references(value)
    elif isinstance(node, list):
        for value in node:
            yield from _references(value)
