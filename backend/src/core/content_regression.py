# SPDX-License-Identifier: Apache-2.0
"""What a rewrite would remove from the file it replaces.

A user once scored a project at 90, generated what the product recommended, approved it, and scored 85. A 1301-byte
Deployment with a pinned image, resource limits and probes had been replaced by a 345-byte one with none of them. It was
valid YAML and a legal Deployment; it was only worse, and nothing asked that question.

So each property a file has now and would lose is named: to the writer, who puts it back unless the prompt decided against
it, and to the user, who sees it before approving. A property the file never had is not a loss, and a new file has nothing
to lose.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from .content_validation import (
    dockerfile_has_no_baked_secrets,
    kubernetes_containers_are_unprivileged,
    kubernetes_manifests_are_well_formed,
)
from .manifest_facts import (
    basename,
    dockerfile_base_pinned,
    dockerfile_healthcheck,
    kubernetes_image_tags_pinned,
    kubernetes_probes,
    kubernetes_resource_limits,
)

#: A guard answers "does this text satisfy the property", given the path and the text.
#:
#: Normalised to one shape here because the underlying validators come in two: the Kubernetes facts
#: take `(paths, contents)` so they can reason across a manifest set, and the Dockerfile ones take a
#: single body. Adapting at the edge keeps the table below readable and leaves both sets of callers
#: untouched.
_Guard = Callable[[str, str], bool]


def _manifest(fact: Callable[[tuple[str, ...], Mapping[str, str]], tuple[bool, str]]) -> _Guard:
    return lambda path, text: bool(fact((path,), {path: text})[0])


def _dockerfile_bool(fact: Callable[[str], bool]) -> _Guard:
    return lambda path, text: bool(basename(path).lower().startswith("dockerfile")) and fact(text)


def _dockerfile_pair(fact: Callable[[str], tuple[bool, str]]) -> _Guard:
    return lambda path, text: bool(basename(path).lower().startswith("dockerfile")) and bool(fact(text)[0])


#: Each property a modification may not silently drop, with the sentence a user is shown.
#:
#: KEYED BY THE READINESS CHECK ID where one exists, so a person can line the refusal up against the
#: line on the readiness screen that would have moved. The message says what would be LOST, not what
#: is missing: "no liveness probe" reads as a pre-existing gap, and this is a regression.
GUARDED_PROPERTIES: Final[tuple[tuple[str, _Guard, str], ...]] = (
    (
        "kubernetes_resource_limits_declared",
        _manifest(kubernetes_resource_limits),
        "the CPU and memory requests and limits its containers currently declare",
    ),
    (
        "kubernetes_probes_declared",
        _manifest(kubernetes_probes),
        "the liveness and readiness probes its containers currently declare",
    ),
    (
        "kubernetes_image_tags_pinned",
        _manifest(kubernetes_image_tags_pinned),
        "the pinned image tag it currently uses, replacing it with `latest` or none",
    ),
    (
        "kubernetes_containers_unprivileged",
        _manifest(kubernetes_containers_are_unprivileged),
        "the absence of privileged containers — the replacement adds one",
    ),
    (
        "kubernetes_manifests_well_formed",
        _manifest(kubernetes_manifests_are_well_formed),
        "a manifest set that parses and carries the fields a Kubernetes object needs",
    ),
    (
        "dockerfile_no_baked_secrets",
        _dockerfile_pair(dockerfile_has_no_baked_secrets),
        "the absence of a hard-coded credential — the replacement introduces one",
    ),
    (
        "dockerfile_healthcheck_present",
        _dockerfile_bool(dockerfile_healthcheck),
        "the HEALTHCHECK instruction it currently declares",
    ),
    (
        "dockerfile_base_image_pinned",
        _dockerfile_bool(dockerfile_base_pinned),
        "the pinned base image it currently uses",
    ),
)


def properties_lost(path: str, before: str, after: str) -> tuple[tuple[str, str], ...]:
    """Which guarded properties `before` satisfies and `after` does not.

    Returns `(check_id, description)` pairs. Empty when nothing regresses, which includes the case
    where the property was already unsatisfied — this refuses a trade, not a pre-existing gap.

    A property is only judged when the BEFORE text satisfies it. That ordering is the whole rule: a
    file that never declared probes is not made worse by a replacement that also does not, and
    demanding otherwise would turn every modification into a full remediation.
    """
    lost: list[tuple[str, str]] = []
    for check_id, guard, description in GUARDED_PROPERTIES:
        try:
            if not guard(path, before):
                continue
            still = guard(path, after)
        except Exception:  # noqa: BLE001 - an unparseable side is not evidence of a regression
            # A fact that cannot read either version tells us nothing. Refusing on that basis would
            # block a correct edit whenever a validator met a shape it did not expect, which is a
            # worse failure than missing one regression.
            continue
        if not still:
            lost.append((check_id, description))
    return tuple(lost)


def regression_findings(
    files: object,
    existing: Mapping[str, str] | None,
) -> tuple[str, ...]:
    """Gate findings for every artifact that would degrade the file it replaces.

    `files` is any iterable of objects carrying `.path` and `.content`; typed loosely so this module
    stays on `core` and does not import `generation`, which §2.2.1 keeps on the other side of the
    domain boundary.
    """
    if not existing:
        return ()

    findings: list[str] = []
    for artifact in files:  # type: ignore[union-attr]
        path = getattr(artifact, "path", "")
        content = getattr(artifact, "content", "")
        before = existing.get(path)
        if not path or before is None or not before.strip():
            # No stored text means this is a create, or a file the scan never read. Either way there
            # is no established property to lose, and inventing one from an empty string would
            # refuse every new file.
            continue
        for check_id, description in properties_lost(path, before, content):
            findings.append(
                f"{path}: this rewrite would remove {description}. "
                f"The file on disk satisfies `{check_id}` and the replacement does not, so approving "
                f"it would lower the readiness score. Keep it, unless the prompt decided against it."
            )
    return tuple(findings)
