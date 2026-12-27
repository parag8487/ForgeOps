# SPDX-License-Identifier: Apache-2.0
"""What makes the engineer's answers usable. Each complaint is a sentence, because it is sent back to be acted on."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from ..core.feasibility import another_platform
from ..core.needed_values import STORE_ADDRESS
from ..core.plan_contract import (
    ALWAYS_ASKED,
    CONTAINER_FILE,
    TOPICS,
    Account,
    Answer,
    Choice,
    Consultation,
    DeliveryStep,
    Evidence,
    FileProposal,
    ImageBuild,
    Question,
    Service,
    path_problem,
)
from ..core.project_dossier import ProjectDossier, looks_like_deployment_file

#: Kinds with nothing running, for which copies and restarts are not a question.
_NOTHING_RUNS: Final = frozenset({"cli", "library", "mobile", "desktop", "static_site"})
#: What everybody is offered, with how to tell that it was offered already. ForgeOps can do the first at once and for
#: nothing; the second is where many people have to go.
_PLACES: Final = (
    (
        re.compile(
            r"\b(?:your|my|own|this|the user's|local)\s+(?:own\s+)?(?:computer|machine|laptop|pc)\b|\blocal(?:ly|host)?\b",
            re.I,
        ),
        Choice(
            id="own_computer",
            label="Your own computer, in Docker",
            detail="ForgeOps builds the containers and starts them here by itself. It costs nothing, and it runs while this computer "
            "and Docker do.",
        ),
    ),
    (
        re.compile(r"\b(?:AWS|Amazon|Google Cloud|GCP|Azure)\b"),
        Choice(
            id="large_cloud",
            label="A large cloud: AWS, Google Cloud or Azure",
            detail="I choose the service that fits this project and write what creates it. You need an account there, and it "
            "costs money. Say below which one it is and what you have there already.",
        ),
    ),
)
#: What a model writes where only the user has the real value.
_MADE_UP: Final = re.compile(
    r"\bexample\.(?:com|org|net)\b|\b(?:your|my)[-_. ]?(?:domain|company|org|app)\b|<[^>]+>", re.I
)
#: What an open question means that only the user could have answered.
NOT_KNOWN: Final = "There is none, or they do not know it. Do without it and do not make one up."
#: A file larger than this cannot be rewritten whole in one answer.
MAX_REWRITE_BYTES: Final = 60_000
_KUBERNETES_NAME: Final = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")


def _located(evidence: Sequence[Evidence], dossier: ProjectDossier) -> list[Evidence]:
    found = []
    for item in evidence:
        path = item.path.replace("\\", "/").removeprefix("./")
        line = dossier.locate(path, item.quote)
        if line is not None:
            found.append(item.model_copy(update={"path": path, "line": line}))
    return found


def ground_consultation(consultation: Consultation, dossier: ProjectDossier) -> Consultation:
    """Give every quote its line, and drop the ones that are not in the project."""
    grounded = consultation.model_copy(deep=True)
    for item in (*grounded.questions, *grounded.settled, *grounded.understanding.concerns):
        item.evidence = _located(item.evidence, dossier)
    for question in grounded.questions:
        if question.kind == "text":
            question.recommended = [r for r in question.recommended if not _MADE_UP.search(r)]
        elif len(question.options) == 1:
            question.recommended = [question.options[0].id]
    _offer_every_place(grounded)
    return grounded


def _offer_every_place(consultation: Consultation) -> None:
    """Add the two places everybody is asked about where the engineer left them out."""
    kinds = {s.kind for s in consultation.understanding.services}
    where = next(
        (q for q in consultation.questions if q.topic == "target" and q.kind != "text" and q.only_if is None), None
    )
    if where is None or (kinds and not kinds - (_NOTHING_RUNS - {"static_site"})):
        return
    missing = [place for named, place in _PLACES if not any(named.search(option.label) for option in where.options)]
    where.options = [*where.options, *(place.model_copy() for place in missing)]
    for option in where.options:
        # People look for the word Docker, and a plain "Your own computer" did not tell them that it runs in containers.
        if _PLACES[0][0].search(option.label) and not re.search(
            r"docker|contain|kubernetes|compose", option.label, re.I
        ):
            option.label = f"{option.label.rstrip('. ')}, in Docker"[:120]


#: An option that says itself that it cannot be had today.
_HAS_TO_WAIT: Final = re.compile(r"\bwait|\buntil\b|\bnot yet\b|\bonce AWS\b|activat|verif", re.I)


def _about_closed(question: Question, closed: Collection[str]) -> Iterator[str]:
    """Options that need a service AWS refuses this login. Carried out, they would stop half-way."""
    for option in question.options:
        # A detail may name services as an example. Only where it runs and where its data is does it say what is needed.
        said = f"{option.label} {option.detail if question.topic in {'target', 'data'} else ''}"
        if not (names := [name for name in closed if re.search(rf"\b{re.escape(name)}\b", said)]):
            continue
        needs = f"needs {', '.join(names)}, and AWS refuses that to the user's account now"
        if option.id in question.recommended:
            yield f"question '{question.id}' recommends '{option.label}', which {needs}. Recommend what can be made today"
        elif not _HAS_TO_WAIT.search(f"{option.label} {option.detail}"):
            yield f"the option '{option.label}' of question '{question.id}' {needs}. It has to say that it waits for AWS"


def consultation_problems(
    consultation: Consultation, dossier: ProjectDossier, *, closed: Collection[str] = ()
) -> list[str]:
    """What is wrong with the engineer's questions. `closed` are the AWS services the user's account cannot use now."""
    problems = [found for question in consultation.questions for found in _about_closed(question, closed)]
    asked = {q.topic for q in consultation.questions}
    settled = {s.topic for s in consultation.settled}
    for topic in TOPICS:
        if topic not in asked | settled:
            problems.append(f"the topic '{topic}' is neither asked about nor settled: {TOPICS[topic]}")
    kinds = {s.kind for s in consultation.understanding.services}
    runs = not kinds or bool(kinds - _NOTHING_RUNS)
    for topic in ALWAYS_ASKED:
        if topic not in asked and (topic == "target" or runs):
            problems.append(f"'{topic}' has to be a question: ask the user about it instead of settling it for them")

    seen: dict[str, Question] = {}
    for question in consultation.questions:
        name = f"question '{question.id}'"
        if question.id in seen:
            problems.append(f"{name} appears twice; every question needs its own id")
        ids = [option.id for option in question.options]
        if question.kind != "text":
            if not ids:  # one is enough: they agree to it, or say something else in their own words
                problems.append(f"{name} needs options to choose from, or kind 'text'")
            problems += [f"{name} has the option id '{i}' twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
            problems += [
                f"{name} recommends '{r}', which is not one of its options"
                for r in question.recommended
                if r not in ids
            ]
            if not question.recommended and len(ids) != 1:
                problems.append(f"{name} has no recommendation: recommend an option and say why")
            if question.kind == "one" and len(question.recommended) > 1:
                problems.append(f"{name} allows one answer and recommends {len(question.recommended)}")
        if question.only_if is not None:
            earlier = seen.get(question.only_if.question)
            if earlier is None:
                problems.append(f"{name} depends on '{question.only_if.question}', which is not an earlier question")
            else:
                options = {o.id for o in earlier.options}
                problems += [
                    f"{name} depends on '{a}', which is not an option of '{earlier.id}'"
                    for a in question.only_if.any_of
                    if a not in options
                ]
        seen[question.id] = question
    return problems


# ─── answers ──────────────────────────────────────────────────────────────────


def applicable_questions(questions: Sequence[Question], answers: Mapping[str, Answer]) -> list[Question]:
    """The questions that matter given what has been answered so far, in order."""
    kept: list[Question] = []
    shown: set[str] = set()
    for question in questions:
        condition = question.only_if
        if condition is not None:
            earlier = answers.get(condition.question)
            if condition.question not in shown or earlier is None or not set(earlier.choice) & set(condition.any_of):
                continue
        kept.append(question)
        shown.add(question.id)
    return kept


#: What stands on the page for a decision the engineer makes later.
STILL_OPEN: Final = "I decide this together with the files, so that it fits the place you chose"


def _goes_elsewhere(questions: Sequence[Question], answers: Mapping[str, Answer]) -> bool:
    """Whether the user chose another place than the recommended one. Every other recommendation was made for that one."""
    return any(
        question.topic == "target"
        and question.kind != "text"
        and (answer := answers.get(question.id)) is not None
        and answer.by == "user"
        and answer.given
        and set(answer.choice) != set(question.recommended)
        for question in questions
    )


def fill_recommended(questions: Sequence[Question], answers: Mapping[str, Answer]) -> dict[str, Answer]:
    """Every open question answered with the recommendation, and marked as the engineer's decision.

    One at a time, because an answer taken here can make a later question matter. For another place than the recommended one
    the other recommendations are worth nothing, so they stay open until the files are chosen.
    """
    filled = {key: value for key, value in answers.items() if value.given}
    elsewhere = _goes_elsewhere(questions, filled)
    while True:
        missing = next((q for q in applicable_questions(questions, filled) if q.id not in filled), None)
        if missing is None:
            return filled
        text = missing.kind == "text"
        if elsewhere and not text:
            filled[missing.id] = Answer(text=STILL_OPEN, by="engineer")
            continue
        filled[missing.id] = Answer(
            choice=[] if text else list(missing.recommended),
            text=missing.recommended[0] if text and missing.recommended else "",
            by="engineer",
        )


def answer_problems(questions: Sequence[Question], answers: Mapping[str, Answer]) -> list[str]:
    problems = []
    for question in applicable_questions(questions, answers):
        answer = answers.get(question.id)
        if answer is None or not answer.given:
            # Only the user knows what a text question asks for, and "nothing" is one of the things they can know.
            if question.kind != "text":
                problems.append(f"'{question.ask}' has no answer yet")
            continue
        options = {o.id for o in question.options}
        problems += [f"'{c}' is not an option of '{question.ask}'" for c in answer.choice if c not in options]
        if question.kind == "one" and len(answer.choice) > 1:
            problems.append(f"'{question.ask}' takes one answer")
    return problems


@dataclass(frozen=True, slots=True)
class Decision:
    """A question that was answered, and the answer, in the words the user saw."""

    asked: str
    answer: str
    #: The user left it to the engineer, who may think again.
    left: bool = False

    @property
    def open(self) -> bool:
        return self.answer == STILL_OPEN


def to_carry_out(questions: Sequence[Question], answers: Mapping[str, Answer]) -> dict[str, Decision]:
    """Everything that was decided, by the id of the question."""
    decided = {}
    for question in applicable_questions(questions, answers):
        if (answer := answers.get(question.id)) is not None and answer.given:
            labels = {o.id: o.label for o in question.options}
            words = [labels[c] for c in answer.choice if c in labels] or [answer.text.strip()]
            decided[question.id] = Decision(question.ask, "; ".join(words), left=answer.by == "engineer")
    return decided


def _accounts_of(proposal: FileProposal, decided: Mapping[str, Decision]) -> dict[str, Account]:
    """What the engineer says becomes of each decision. A model is asked for the id, and may write the question instead."""
    accounts = {_plain(account.decision): account for account in proposal.decisions}
    found = {}
    for decision, what in decided.items():
        names = map(_plain, (decision, what.asked, f"{decision} {what.asked}"))
        if (account := next((accounts[n] for n in names if n in accounts), None)) is not None:
            found[decision] = account
    return found


def decided_anew(proposal: FileProposal, decided: Mapping[str, Decision]) -> dict[str, Answer]:
    """What the engineer had recommended before it knew what the user chose, and decides differently now."""
    return {
        decision: Answer(text=account.instead.strip(), by="engineer")
        for decision, account in _accounts_of(proposal, decided).items()
        if account.instead.strip() and decided[decision].left
    }


# ─── files and delivery ───────────────────────────────────────────────────────


#: What lies in the folder a step of this kind works in.
_MODULE_FILES: Final = {
    "opentofu": re.compile(r"(?:^|/)[^/]+\.(?:tf|tofu)(?:\.json)?$"),
    "helm": re.compile(r"(?:^|/)Chart\.yaml$"),
}
#: The steps that build an image from a file they are given. Others only pass it on.
_BUILDS: Final = frozenset({"docker", "compose", "kubernetes", "helm", "opentofu"})
_ANOTHER_CLOUD: Final = re.compile(r"google|gcp|azure|cloudflare|digital ?ocean|hetzner|linode|vercel", re.I)


def _folder_of(step: DeliveryStep, planned: Collection[str], existing: Collection[str]) -> str | None:
    """The folder of a module or a chart: the one that was named, or the only one its files can mean."""
    files = _MODULE_FILES[step.kind]
    named = (step.settings.directory or "").replace("\\", "/").removeprefix("./").strip("/")
    named = posixpath.dirname(named) or "." if files.search(named) else named
    if named and any((posixpath.dirname(p) or ".") == named for p in {*planned, *existing} if files.search(p)):
        return named
    for paths in (step.files, planned, existing):
        folders = {posixpath.dirname(p) for p in paths if files.search(p)}
        # A module may have others inside it. The one that holds them all is the one that is applied.
        outer = [f for f in folders if all(o == f or not f or o.startswith(f + "/") for o in folders)]
        if outer:
            return outer[0] or "."
    return named or None


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _unused_container_files(proposal: FileProposal) -> list[str]:
    """What is planned to build an image from, and no step builds."""
    used = {path for step in proposal.delivery if step.kind in _BUILDS for path in step.files}
    used |= {image.dockerfile for step in proposal.delivery for image in step.settings.images}
    used |= {site.dockerfile for step in proposal.delivery for site in step.settings.sites if site.dockerfile}
    return [file.path for file in proposal.files if CONTAINER_FILE.search(file.path) and file.path not in used]


def normalise_proposal(
    proposal: FileProposal, dossier: ProjectDossier, *, finding_ids: Collection[str], for_aws: bool = False
) -> FileProposal:
    """Replace what the engineer assumed with what can be looked up: whether a file exists, which findings are real, which
    folder a module is in, and which image it runs. `for_aws` says that this was decided to go to AWS."""
    result = proposal.model_copy(deep=True)
    existing = {path.lower(): path for path in dossier.paths}
    for file in result.files:
        file.path = file.path.replace("\\", "/").removeprefix("./")
        # The project's own spelling wins, so a file is rewritten rather than duplicated beside itself.
        file.path = existing.get(file.path.lower(), file.path) if file.path.lower() in existing else file.path
        file.action = "replace" if file.path in dossier.paths else "create"
        file.fixes = [f for f in file.fixes if f in finding_ids]
    for item in result.left_out:
        item.findings = [f for f in item.findings if f in finding_ids]
    for step in result.delivery:
        step.files = [p.replace("\\", "/").removeprefix("./") for p in step.files]
        for image in step.settings.images:
            image.dockerfile = image.dockerfile.replace("\\", "/").removeprefix("./")
        if step.kind in _MODULE_FILES:
            step.settings.directory = _folder_of(step, [f.path for f in result.files], dossier.paths)
        if for_aws and step.kind == "opentofu" and not _ANOTHER_CLOUD.search(f"{step.title} {step.what_happens}"):
            step.settings.cloud = "aws"
    handed_over = {p for s in result.delivery for p in (*s.files, *(i.dockerfile for i in s.settings.images))}
    for file in result.files:
        # The user is warned before their own code is changed, and only then.
        settings = file.path.rpartition("/")[2].startswith(".env")
        if settings or file.path in handed_over or looks_like_deployment_file(file.path, None):
            file.kind = "deployment"
        elif file.action == "replace" and file.path not in dossier.deployment_files:
            file.kind = "application"
    for account in result.decisions:
        account.files = [p.replace("\\", "/").removeprefix("./") for p in account.files]
    in_aws = [step for step in result.delivery if step.settings.cloud == "aws"]
    for step in in_aws:
        if _unused_container_files(result):  # what runs here is a container, and this is no website
            step.settings.sites = [site for site in step.settings.sites if site.directory or site.dockerfile]
    if len(in_aws) == 1 and not (in_aws[0].settings.images or in_aws[0].settings.sites):
        unused = _unused_container_files(result)
        if len(unused) == 1 and "/" not in unused[0]:  # one further down may be built from its folder or from the top
            in_aws[0].settings.images = [ImageBuild(name="app", dockerfile=unused[0])]
    return result


def is_at_home(questions: Sequence[Question], answers: Mapping[str, Answer]) -> bool:
    """Whether everything is to run on the user's own computer."""
    for question in questions:
        if question.topic == "target" and (answer := answers.get(question.id)) is not None and answer.given:
            places = [f"{o.label}" for o in question.options if o.id in answer.choice] or [answer.text]
            return all(_PLACES[0][0].search(place) for place in places)
    return False


#: Services somebody else runs, and an account with them.
_RENTED: Final = re.compile(
    r"\bmanaged\b|\bhosted\b|\bexternal\b|\bSupabase\b|\bNeon\b|\bRender\b|\bRailway\b|\bHeroku\b|\bPlanetScale\b|\bUpstash\b|"
    r"\bRDS\b|\bAurora\b|\bElastiCache\b|\bCloud SQL\b|\bAtlas\b",
    re.I,
)


def _asked_for_their_own(step: DeliveryStep, name: str, decided: Mapping[str, Decision]) -> Iterator[str]:
    """The user would have to type the address of something that this very step starts."""
    asked = [one for one in step.settings.environment if STORE_ADDRESS.match(one)]
    rented = any(_RENTED.search(what.answer) and not what.left for what in decided.values())
    if step.kind == "compose" and asked and not rented:
        yield (
            f"{name} asks the user for {', '.join(asked)}, the address of something the Compose file starts itself, so they "
            "have no such value. Leave it out of settings.environment and write the address in the Compose file, with the "
            "name of the service. Only a password in it comes from the user, under a name of its own"
        )


def _about_cloudflare(step: DeliveryStep, name: str, parts: Sequence[Service]) -> Iterator[str]:
    if step.kind != "cloudflare":
        return
    if len(step.settings.sites) != 1:
        yield f"{name} needs exactly one entry in settings.sites, which says where the finished files of the website are"
    if step.settings.environment:
        yield (
            f"{name} lists values the user supplies ({', '.join(step.settings.environment)}). Files in a browser can keep no secret. "
            "Leave settings.environment empty, and give what the build needs a default in its Dockerfile"
        )


#: Parts that go on running, each as a program of its own.
_GOES_ON: Final = frozenset({"web", "api", "worker", "model_server"})


def _forgotten_parts(proposal: FileProposal, parts: Sequence[Service]) -> Iterator[str]:
    """A step of the kind `docker` starts one program. A project that has more of them would run in part only."""
    kinds = [step.kind for step in proposal.delivery if step.kind not in {"github", "manual"}]
    programs = {part.runs_with.strip() or part.name: part.name for part in parts if part.kind in _GOES_ON}
    if kinds and set(kinds) == {"docker"} and len(programs) > len(kinds):
        yield (
            f"the delivery starts {len(kinds)} container{'s' if len(kinds) > 1 else ''}, and {len(programs)} parts of this "
            f"project run at the same time: {', '.join(programs.values())}. Start all of them, together with the database, "
            "the queue or the cache they need. For one computer that is one step of the kind compose"
        )


def proposal_problems(
    proposal: FileProposal,
    dossier: ProjectDossier,
    *,
    decided: Mapping[str, Decision] | None = None,
    parts: Sequence[Service] = (),
    at_home: bool = False,
) -> list[str]:
    """`decided` is what the files have to carry out, `parts` what the project consists of, and `at_home` whether all of it
    runs on the user's own computer."""
    if proposal.impossible:
        return []  # nothing is planned, and the user is told why
    problems = list(_forgotten_parts(proposal, parts))
    if not proposal.delivery:
        problems.append(
            "the delivery is empty: say how the result gets to where it runs, or say in `impossible` why it cannot"
        )
    seen: set[str] = set()
    for file in proposal.files:
        if (reason := path_problem(file.path)) is not None:
            problems.append(f"'{file.path}' cannot be written: {reason}")
        if file.path.lower() in seen:
            problems.append(f"'{file.path}' is listed twice")
        seen.add(file.path.lower())
        current = dossier.by_path.get(file.path)
        if current is not None and current.redacted:
            problems.append(
                f"'{file.path}' cannot be replaced: it holds a secret that was removed before you saw it, so rewriting it would "
                "lose the real value. Leave it alone, or put the new version in a new file"
            )
        elif current is not None and current.size_bytes > MAX_REWRITE_BYTES:
            problems.append(f"'{file.path}' is too large to be rewritten whole; choose a smaller file or a new one")
        ids = [d.id for d in file.details]
        problems += [
            f"'{file.path}' has the detail id '{i}' twice" for i in sorted({i for i in ids if ids.count(i) > 1})
        ]

    available = {f.path for f in proposal.files} | dossier.paths
    accounts = _accounts_of(proposal, decided or {})
    for decision, what in (decided or {}).items():
        account = accounts.get(decision)
        if account is not None and account.instead.strip() and not what.left:
            problems.append(
                f"the decision '{decision}' ({what.answer}) is not yours to change: the user chose it themselves. Leave "
                "`instead` empty and carry it out"
            )
        instead = account.instead.strip() if account is not None else ""
        if what.open:
            if not instead:
                problems.append(
                    f"the decision '{decision}' ({what.asked}) is open: the user left it to you and chose another place than you "
                    "had recommended. Decide it now for that place, and write what you decide in `instead`"
                )
            continue
        if at_home and what.left and _RENTED.search(what.answer) and not instead:
            problems.append(
                f"the decision '{decision}' ({what.answer}) was your recommendation before the user chose their own computer. "
                "It needs an account with somebody else, which nobody has agreed to. Decide it anew for that computer, in "
                "`instead`, and let the files start it there"
            )
        if account is None or not (account.files or account.without_file.strip() or (what.left and instead)):
            problems.append(
                f"nothing says what becomes of the decision '{decision}' ({what.answer}). It has to be carried out: name in "
                "`decisions` the files that do it, or what does it without a file"
            )
            continue
        problems += [
            f"the decision '{decision}' is said to be carried out by '{p}', which neither exists nor is one of your files"
            for p in account.files
            if p not in available
        ]
    for index, step in enumerate(proposal.delivery, start=1):
        name = f"delivery step {index} ({step.kind})"
        if (named := another_platform(step)) is not None:
            problems.append(
                f"{name} is called '{step.title}' and its kind goes somewhere else than {named}. Use the kind for {named} when there "
                "is one, and otherwise `github` or `manual`. The user has to get the place they chose"
            )
        problems += _about_cloudflare(step, name, parts)
        problems += _asked_for_their_own(step, name, decided or {})
        problems += [
            f"{name} uses '{p}', which neither exists nor is one of your files"
            for p in step.files
            if p not in available
        ]
        if step.kind in {"docker", "compose", "kubernetes"} and not step.files:
            problems.append(f"{name} names no file to use")
        problems += [
            f"{name} keeps '{directory}', which is not the absolute path of a directory inside the container"
            for directory in step.settings.volumes
            if not re.fullmatch(r"/[^:,\s]*[^:,\s/][^:,\s]*", directory)
        ]
        problems += [
            f"{name} builds the image '{image.name}' from '{image.dockerfile}', which neither exists nor is one of your files"
            for image in step.settings.images
            if image.dockerfile not in available
        ]
        if any(not (site.directory or site.dockerfile) for site in step.settings.sites):
            problems.append(
                f"{name} does not say where the finished files of the website are. Each entry of settings.sites needs "
                "`directory`, or `dockerfile` and `path`. Something that is no website has none"
            )
        if step.kind == "opentofu" and any(not site.bucket for site in step.settings.sites):
            problems.append(f"{name} does not say which output of the module names the bucket of the website")
        if step.settings.cloud == "aws" and not step.settings.sites and (unused := _unused_container_files(proposal)):
            problems.append(
                f"{name} builds no image from {', '.join(repr(p) for p in unused)}, and neither does another step. List in its "
                "settings.images each image that runs in AWS, with a short name, its dockerfile and its context"
            )
        if step.kind in {"kubernetes", "helm"} and step.settings.environment and not step.settings.secret:
            problems.append(
                f"{name} needs values the user supplies ({', '.join(step.settings.environment)}), so it needs settings.secret, "
                "the name of the Secret its workloads read them from"
            )
        if step.settings.secret and not _KUBERNETES_NAME.match(step.settings.secret):
            problems.append(f"{name} has the Secret '{step.settings.secret}', which is not a name Kubernetes accepts")
        if step.kind in {"opentofu", "helm"}:
            directory = (step.settings.directory or "").strip("/")
            if not directory:
                problems.append(
                    f"{name} needs settings.directory, the directory that holds the {'module' if step.kind == 'opentofu' else 'chart'}"
                )
            elif directory != "." and not any(p.startswith(directory + "/") for p in available):
                problems.append(f"{name} uses the directory '{directory}', which has no files in it")
    return problems
