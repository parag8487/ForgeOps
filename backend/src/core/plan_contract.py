# SPDX-License-Identifier: Apache-2.0
"""The deployment plan: the one description of a deployment that every part of the product works from.

The engineer writes it with the user, generation reads which files to write from it, and a deployment reads how to
deliver them from it. File names appear only as data. Nothing in the product decides what a file is called.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model
from pydantic.json_schema import SkipJsonSchema

Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")]
Topic = Literal[
    "target",
    "packaging",
    "exposure",
    "scaling",
    "recovery",
    "data",
    "config_secrets",
    "cicd",
    "observability",
    "environments",
    "cost_security",
    "ml",
]
#: What each topic is about, in the words the model is given. A topic is a thing to think about, never an answer.
TOPICS: Final[dict[Topic, str]] = {
    "target": "Where it should run: this machine, a server, Kubernetes, AWS, Google Cloud, Azure, Vercel, Cloudflare Pages, an existing pipeline, or several.",
    "packaging": "Whether it needs containers at all, one image or several, or a platform that builds from source.",
    "exposure": "How people or other systems reach it: domain, HTTPS, public or private, load balancer, WebSockets, or nothing at all.",
    "scaling": "How many copies run: one, a fixed number, or automatic scaling between a minimum and a maximum and on what signal. What in the code prevents running two copies.",
    "recovery": "What happens when it crashes, a release is bad, or a machine is lost: restarts, health checks, rollback, backups.",
    "data": "Datastores: which, managed or self-run, migrations, persistence, backups. Files written to local disk.",
    "config_secrets": "Environment variables and credentials: which are needed and who provides them. ForgeOps asks the user for every value itself, seals it and hands it to the deployment, so where to keep them is a question only when the platform has a store that several systems share.",
    "cicd": "How a change reaches production: tests, image builds, approvals, which branch, which system.",
    "observability": "Logs, metrics, traces, alerts, and who is told when something breaks.",
    "environments": "Development, staging, production: which exist and how they differ.",
    "cost_security": "Budget, machine sizes, network exposure, least privilege, image and dependency scanning, compliance.",
    "ml": "Models: where the weights live, GPU or CPU, batch or real-time serving, latency, model versions, retraining.",
}

#: Topics that turn on what the person wants, has or can spend. Deciding them silently is deciding for the user.
ALWAYS_ASKED: Final[tuple[Topic, ...]] = ("target", "packaging", "scaling", "recovery")


class _Contract(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Evidence(_Contract):
    """A line in the project. The model copies the words; the line number is looked up, never believed."""

    path: str
    quote: str = Field(max_length=400)
    #: Not in the schema a model is shown, so that none is asked for a number it would have to guess.
    line: SkipJsonSchema[int | None] = None


class Choice(_Contract):
    id: Slug
    label: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=600, description="What choosing this means for THIS project.")


class OnlyIf(_Contract):
    question: Slug
    any_of: list[Slug] = Field(min_length=1)


class _Ask(_Contract):
    id: Slug
    ask: str = Field(min_length=5, max_length=400, description="The question, in plain words.")
    why: str = Field(max_length=600, description="Why it matters for this project.")
    kind: Literal["one", "many", "text"]
    options: list[Choice] = Field(default_factory=list, max_length=10)
    recommended: list[str] = Field(default_factory=list, description="Option ids, or one suggested text answer.")
    because: str = Field(default="", max_length=600, description="Why that is the recommendation.")
    evidence: list[Evidence] = Field(default_factory=list, max_length=6)
    only_if: OnlyIf | None = Field(default=None, description="Ask only when an earlier question was answered this way.")


class Question(_Ask):
    topic: Topic


class Answer(_Contract):
    """What was decided for one question, and by whom."""

    choice: list[str] = Field(default_factory=list, max_length=10)
    text: str = Field(default="", max_length=2000)
    by: Literal["user", "engineer"] = "user"

    @property
    def given(self) -> bool:
        return bool(self.choice or self.text.strip())


class Settled(_Contract):
    """A topic the project itself already answers, so the user is told rather than asked."""

    topic: Topic
    decision: str = Field(min_length=3, max_length=1000)
    because: str = Field(default="", max_length=600)
    evidence: list[Evidence] = Field(default_factory=list, max_length=6)


class Service(_Contract):
    name: str = Field(max_length=120)
    path: str = Field(default=".", max_length=400)
    kind: Literal[
        "web",
        "api",
        "worker",
        "job",
        "static_site",
        "model_server",
        "cli",
        "library",
        "mobile",
        "desktop",
        "infrastructure",
        "other",
    ]
    runs_with: str = Field(default="", max_length=300, description="The command that starts it.")
    port: int | None = Field(default=None, ge=1, le=65535)


class Concern(_Contract):
    title: str = Field(max_length=160)
    detail: str = Field(max_length=800)
    severity: Literal["blocker", "warning", "note"]
    evidence: list[Evidence] = Field(default_factory=list, max_length=6)


class Understanding(_Contract):
    summary: str = Field(min_length=20, max_length=1600)
    services: list[Service] = Field(default_factory=list, max_length=40)
    concerns: list[Concern] = Field(default_factory=list, max_length=20)


class Consultation(_Contract):
    understanding: Understanding
    questions: list[Question] = Field(max_length=24)
    settled: list[Settled] = Field(default_factory=list, max_length=24)


class TopicAnswer(_Contract):
    """What the engineer does about one topic: asks the user, or says why nothing has to be asked.

    Kept this flat for a reason: with one more object in here, twelve times over, Gemini refuses the schema as having too
    many states, and then holds no answer to any shape.
    """

    questions: list[_Ask] = Field(default_factory=list, max_length=4, description="Empty when the topic is settled.")
    settled: str = Field(
        default="",
        max_length=1000,
        description="What the project already answers and how, or why the topic does not apply. Empty when the user is asked.",
    )


class _ConsultationAnswer(_Contract):
    """A consultation as the model writes it: one entry for every topic, so that none can be passed over in silence."""

    understanding: Understanding

    def consultation(self) -> Consultation:
        questions, settled = [], []
        for topic in TOPICS:
            answer: TopicAnswer = getattr(self, topic)
            questions += [Question(topic=topic, **asked.model_dump()) for asked in answer.questions]
            if len(decision := answer.settled.strip()) >= 3 and not answer.questions:
                settled += [Settled(topic=topic, decision=decision)]
        return Consultation(understanding=self.understanding, questions=questions, settled=settled)


_ASK_IT = (
    " Ask the user this whenever something runs, even when the code allows only one good answer; recommend that one."
)
_topic_fields: dict[str, Any] = {
    topic: (TopicAnswer, Field(description=about + (_ASK_IT if topic in ALWAYS_ASKED else "")))
    for topic, about in TOPICS.items()
}
ConsultationAnswer = create_model("ConsultationAnswer", __base__=_ConsultationAnswer, **_topic_fields)


class Detail(_Contract):
    """One thing a file may or may not contain, which the user switches on or off."""

    id: Slug
    label: str = Field(min_length=2, max_length=160)
    why: str = Field(default="", max_length=500)
    recommended: bool = True
    #: The user's decision. Starts as the recommendation.
    on: bool | None = None

    @property
    def wanted(self) -> bool:
        return self.recommended if self.on is None else self.on


class PlannedFile(_Contract):
    path: str = Field(min_length=1, max_length=400)
    action: Literal["create", "replace"] = "create"
    kind: Literal["deployment", "application"] = Field(
        default="deployment", description="'application' when it changes the project's own source code."
    )
    purpose: str = Field(max_length=500)
    because: str = Field(default="", max_length=700, description="Why this project needs it.")
    needed: bool = Field(default=False, description="True when the deployment cannot work without it.")
    details: list[Detail] = Field(default_factory=list, max_length=16)
    fixes: list[str] = Field(default_factory=list, description="Ids of the readiness findings it resolves.")
    #: The user's decision, and anything they said about this file.
    include: bool = True
    note: str = Field(default="", max_length=1000)


#: A file an image is built from, whatever it is called besides.
CONTAINER_FILE: Final = re.compile(
    r"(?:^|/)(?!.*\.dockerignore$)(?:[\w.-]*dockerfile[\w.-]*|containerfile[\w.-]*)$", re.I
)


class ImageBuild(_Contract):
    name: str = Field(
        max_length=300,
        description="kubernetes and helm: exactly the image name the manifests or the chart use, with its tag. opentofu: a short "
        "name such as `web`; the module gets the finished reference in its variable `image_web`.",
    )
    dockerfile: str = Field(max_length=400)
    context: str = Field(default=".", max_length=400)
    platform: Literal["linux/amd64", "linux/arm64"] | None = Field(
        default=None, description="What it runs on. Left out, it is built for the computer that builds it."
    )


class SiteUpload(_Contract):
    """The finished files of a website, which are sent to a bucket after the module has made it."""

    directory: str | None = Field(
        default=None, max_length=400, description="Where the files are in the project, when nothing has to be built."
    )
    dockerfile: str | None = Field(default=None, max_length=400, description="Otherwise the image that builds them.")
    context: str = Field(default=".", max_length=400)
    path: str | None = Field(
        default=None, max_length=400, description="Where the finished files are in that image, such as /app/dist."
    )
    bucket: str = Field(
        default="", max_length=120, description="opentofu: the module's output that is the name of the bucket."
    )
    distribution: str | None = Field(
        default=None, max_length=120, description="The module's output that is the id of the CloudFront distribution."
    )


class DeliverySettings(_Contract):
    context: str | None = Field(
        default=None, description="docker: the build context directory, relative to the project."
    )
    container_port: int | None = Field(default=None, ge=1, le=65535)
    host_port: int | None = Field(default=None, ge=1, le=65535)
    health_path: str | None = Field(default=None, max_length=200)
    volumes: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="docker: the directories inside the container whose contents have to survive a new container.",
    )
    namespace: str | None = Field(default=None, max_length=63)
    release: str | None = Field(default=None, max_length=53, description="helm: the release name.")
    directory: str | None = Field(
        default=None,
        description="opentofu: the module directory. helm: the chart directory. vercel: the folder of the project that holds the site, "
        "with its own package.json or index.html; '.' for the whole project.",
    )
    environment: list[str] = Field(default_factory=list, description="Names of the variables the user has to provide.")
    secret: str | None = Field(
        default=None,
        max_length=253,
        description="kubernetes and helm: the Secret the workloads read these variables from. ForgeOps creates it.",
    )
    images: list[ImageBuild] = Field(
        default_factory=list,
        max_length=8,
        description="kubernetes, helm and opentofu: the images that have to be built from this project first.",
    )
    cloud: Literal["aws"] | None = Field(
        default=None,
        description="opentofu: `aws` when the module makes things in AWS. ForgeOps then signs in, keeps the state, builds and "
        "stores the images and the values, and works out what it costs.",
    )
    sites: list[SiteUpload] = Field(
        default_factory=list,
        max_length=4,
        description="opentofu with AWS: websites whose files go to a bucket. cloudflare: the one website that is published.",
    )


class DeliveryStep(_Contract):
    kind: Literal["docker", "compose", "kubernetes", "helm", "opentofu", "github", "vercel", "cloudflare", "manual"]
    title: str = Field(max_length=160)
    what_happens: str = Field(default="", max_length=800)
    files: list[str] = Field(default_factory=list, max_length=32, description="The files this step uses, in order.")
    settings: DeliverySettings = Field(default_factory=DeliverySettings)
    needs: list[str] = Field(default_factory=list, max_length=12, description="What the user must have or do first.")


class LeftOut(_Contract):
    what: str = Field(max_length=200)
    because: str = Field(max_length=500)
    findings: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Ids of the readiness findings that do not apply for this reason.",
    )


class Account(_Contract):
    """What becomes of one decision."""

    decision: str = Field(max_length=600, description="Its id: only what stands in brackets before it.")
    files: list[str] = Field(default_factory=list, max_length=12, description="The files that carry it out.")
    without_file: str = Field(
        default="", max_length=400, description="Only when nothing has to be written for it: what does it then."
    )
    instead: str = Field(
        default="",
        max_length=400,
        description="Only for one the user left to you that does not fit what they chose: what you decide now, in a sentence for them.",
    )


class Conflict(_Contract):
    """Something the user chose that cannot be had, alone or together with something else they chose."""

    what: str = Field(
        min_length=10, max_length=500, description="What cannot be done and why, in words of the user's choices."
    )
    instead: str = Field(min_length=5, max_length=400, description="Which answer to change, and to what.")


class FileProposal(_Contract):
    #: Asked for before anything else, so that nothing is planned that could never work.
    impossible: list[Conflict] = Field(
        default_factory=list,
        max_length=4,
        description="Only when what the user chose cannot work: two choices that exclude each other, or one this project cannot "
        "do. Something that is only unwise or costs more is no conflict. Usually empty.",
    )
    #: Comes first, so that every decision is thought of before the files are.
    decisions: list[Account] = Field(max_length=40, description="One for every decision, in their order.")
    files: list[PlannedFile] = Field(max_length=32)
    delivery: list[DeliveryStep] = Field(max_length=8)
    left_out: list[LeftOut] = Field(default_factory=list, max_length=16)


# ─── paths ────────────────────────────────────────────────────────────────────

_SECRET_NAMES: Final = re.compile(r"^(?:\.env(?!\.(?:example|sample|template)$)(?:\..*)?|.*\.pem|id_rsa.*)$", re.I)


def path_problem(path: str) -> str | None:
    """Why ForgeOps will not write `path`, or None. The name itself is never a reason, except for a secret file."""
    normalised = path.replace("\\", "/")
    if not normalised.strip() or normalised.endswith("/"):
        return "it names no file"
    if any(ord(char) < 32 for char in normalised):
        return "it contains a control character"
    if normalised.startswith("/") or re.match(r"^[A-Za-z]:", normalised) or ".." in normalised.split("/"):
        return "it is not inside the project"
    if normalised.split("/")[0] == ".git":
        return "it is inside Git's own directory"
    if _SECRET_NAMES.match(normalised.rsplit("/", 1)[-1]):
        return "it is where real credentials are kept, and ForgeOps never writes those"
    return None


def included_files(files: Iterable[PlannedFile]) -> list[PlannedFile]:
    return [f for f in files if f.include]


def missing_files(step: DeliveryStep, files: Iterable[PlannedFile]) -> list[str]:
    """What `step` uses that will not exist, because the user switched it off. Such a step cannot run."""
    off = [f.path for f in files if not f.include and f.action == "create"]
    built = [*(image.dockerfile for image in step.settings.images), *(site.dockerfile for site in step.settings.sites)]
    used = {*step.files, *(dockerfile for dockerfile in built if dockerfile)}
    directory = (step.settings.directory or "").strip("/")
    return [path for path in off if path in used or (directory not in {"", "."} and path.startswith(f"{directory}/"))]


def steps_that_can_run(steps: Iterable[DeliveryStep], files: Iterable[PlannedFile]) -> list[DeliveryStep]:
    files = list(files)
    return [step for step in steps if not missing_files(step, files)]


#: Where a readiness finding may turn out not to matter, by the prefix of its id. A secret in the open always matters.
_CAN_BE_UNNECESSARY: Final = (
    "dockerfile_",
    "dockerignore_",
    "ci_",
    "pipeline_",
    "kubernetes_",
    "helm_",
    "compose_",
    "iac_",
    "rollout_",
)


def waived_findings(left_out: Iterable[Mapping[str, Any] | LeftOut]) -> dict[str, str]:
    """The readiness findings a plan has no use for, each with the reason that was given for it."""
    waived: dict[str, str] = {}
    for item in left_out:
        data = item.model_dump() if isinstance(item, LeftOut) else item
        for finding in data.get("findings") or []:
            if str(finding).startswith(_CAN_BE_UNNECESSARY):
                waived[str(finding)] = str(data.get("because") or "The deployment plan does not need it.")
    return waived


#: The longest prompt there is, whoever wrote it. What the engineer writes has to fit back through the page's editor.
MAX_BRIEF_CHARS: Final = 120_000

_FILES_SECTION: Final = re.compile(r"^##\s+(?:\d+[.)]\s*)?files\b[^\n]*\n(?P<body>[\s\S]*?)(?=^##\s|\Z)", re.I | re.M)
_FILE_HEADING: Final = re.compile(r"^###\s+[`*]*(?P<path>[^\s`*]+)[`*]*(?:\s*[—:–-]+\s*(?P<rest>[^\n]*))?\s*$", re.M)


def files_in_brief(brief: str) -> dict[str, str]:
    """The files a prompt asks for: each `### path` under its `## Files` heading, with what is said about it.

    The prompt is what the user reads and may edit, so it decides. A file added or removed there is added or removed.
    """
    section = _FILES_SECTION.search(brief)
    if section is None:
        return {}
    body = section.group("body")
    headings = list(_FILE_HEADING.finditer(body))
    found: dict[str, str] = {}
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        about = "\n".join(
            part for part in ((heading.group("rest") or "").strip(), body[heading.end() : end].strip()) if part
        )
        found[heading.group("path").replace("\\", "/")] = about
    return found
