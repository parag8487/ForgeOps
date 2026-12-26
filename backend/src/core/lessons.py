# SPDX-License-Identifier: Apache-2.0
"""What a repair teaches about other projects: which sentence may be kept, whom it concerns, and whether files follow it.

Nothing here asks a model or a database. In `core` because the engineer, the writer and the settler all need it and may not
import each other. The design is `docs/superpowers/specs/2026-12-27-learning-from-repairs-design.md`.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Final, Protocol

from pydantic import BaseModel, Field

from ..secrets.redaction import redact_source
from .project_dossier import ProjectDossier

#: The kinds of file a lesson can be about, and the ways of delivering that use them.
FILE_KINDS: Final[dict[str, frozenset[str]]] = {
    "dockerfile": frozenset({"docker", "compose", "kubernetes", "helm", "opentofu", "github"}),
    "compose": frozenset({"compose"}),
    "kubernetes": frozenset({"kubernetes", "helm"}),
    "workflow": frozenset({"github"}),
    "opentofu": frozenset({"opentofu"}),
}
ANY_FILE: Final = "any"
#: What a prompt has room for. A lesson that crowds out the task makes the answer worse.
MAX_GIVEN: Final = 12
MAX_GIVEN_CHARS: Final = 2_400


class Lesson(BaseModel):
    """What the model says a failure teaches. Every field is lenient: a bad lesson is dropped, never a reason to ask again."""

    rule: str = Field(
        default="",
        description="One sentence of at most 200 characters that would have prevented this in any other project of this "
        "kind, as an instruction to an engineer. No name, path, port or value of this project.",
    )
    for_projects_with: list[str] = Field(
        default_factory=list,
        description="One to three technologies a project must all have for this to matter to it, as they are named in its "
        "dependencies or files, for example django, gunicorn, postgres, aws.",
    )
    file: str = Field(
        default=ANY_FILE,
        description="The kind of file it is about: dockerfile, compose, kubernetes, workflow, opentofu, or any.",
    )
    must_have: str = Field(
        default="",
        description="If one or two words show that such a file follows the rule, those words, exactly as they stand in the "
        "corrected file. Otherwise empty.",
    )
    must_not_have: str = Field(
        default="",
        description="If one or two words show that such a file breaks the rule, those words, exactly as they stand in the "
        "wrong file. Otherwise empty.",
    )


def kind_of(path: str, body: str) -> str | None:
    """Which of the kinds above a file is, by its name and, where names are free, by its content."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".dockerignore"):
        return None
    if name in {"dockerfile", "containerfile"} or name.startswith("dockerfile.") or name.endswith(".dockerfile"):
        return "dockerfile"
    if "/.github/workflows/" in f"/{path}":
        return "workflow"
    if name.endswith((".tf", ".tofu")):
        return "opentofu"
    if name.endswith((".yml", ".yaml")):
        if re.search(r"^apiVersion:", body, re.M) and re.search(r"^kind:", body, re.M):
            return "kubernetes"
        if re.search(r"^services:", body, re.M):
            return "compose"
    return None


#: Names one thing goes by. The first is what is stored.
_SAME: Final = (
    ("postgres", "postgresql", "psycopg", "psycopg2", "psycopg2-binary", "asyncpg", "pgvector"),
    ("mongo", "mongodb", "mongoose", "pymongo"),
    ("redis", "ioredis", "valkey"),
    ("mysql", "mysql2", "mariadb", "mysqlclient", "pymysql"),
    ("node", "nodejs", "node.js"),
    ("go", "golang"),
    ("python", "python3"),
    ("compose", "docker-compose", "docker compose"),
    ("opentofu", "terraform", "tofu"),
    ("kubernetes", "k8s"),
    ("next", "nextjs", "next.js"),
    ("react", "reactjs", "react-dom"),
    ("vue", "vuejs", "vue.js"),
    ("aws", "amazon web services", "amazon"),
)
_ALIAS: Final = {name: names[0] for names in _SAME for name in names}
_LANGUAGES: Final = {
    ".py": "python",
    ".js": "node",
    ".mjs": "node",
    ".ts": "typescript",
    ".tsx": "react",
    ".jsx": "react",
    ".go": "go",
    ".rb": "ruby",
    ".php": "php",
    ".java": "java",
    ".kt": "kotlin",
    ".cs": "dotnet",
    ".rs": "rust",
    ".ex": "elixir",
    ".tf": "opentofu",
}
_DEPENDENCIES: Final = re.compile(
    r"(^|/)(requirements[\w.-]*\.txt|pyproject\.toml|pipfile|setup\.(py|cfg)|package\.json|go\.mod|gemfile|composer\.json|"
    r"pom\.xml|build\.gradle(\.kts)?|cargo\.toml|mix\.exs|environment\.ya?ml|[\w.-]+\.csproj)$",
    re.I,
)
_IMAGES: Final = re.compile(r"^\s*(?:FROM|image:)\s+[\"']?([\w./-]+)", re.I | re.M)
_WORD: Final = re.compile(r"[a-z][a-z0-9]*(?:[._+-][a-z0-9]+)*")


def term(word: str) -> str:
    cleaned = " ".join(word.strip().strip("`'\"").lower().split())
    return _ALIAS.get(cleaned, cleaned)


#: Not what a project depends on but where it goes, so a library of that name says nothing about it.
_DECIDED: Final = frozenset({"aws", "docker", "compose", "kubernetes", "opentofu"})


def _parts(text: str) -> set[str]:
    """The words of a text, whole and in their parts: `go-sqlite3` is about sqlite too."""
    words = _WORD.findall(text)
    parts = {part.rstrip("0123456789") for word in words for part in re.split(r"[-_.+]", word)}
    return {term(word) for word in (*words, *(part for part in parts if len(part) >= 3))}


def vocabulary(dossier: ProjectDossier, *, to_aws: bool = False) -> frozenset[str]:
    """What this project is made of: its languages, what it depends on, the images it names, and where it goes."""
    return _by_itself(dossier, to_aws=to_aws) | _images(dossier)


def _by_itself(dossier: ProjectDossier, *, to_aws: bool) -> frozenset[str]:
    """The same without the images. Those are mostly the choice of whoever wrote the files, and a new project has none yet."""
    words: set[str] = {"aws"} if to_aws else set()
    for path, body in dossier.bodies.items():
        name = path.rsplit("/", 1)[-1].lower()
        words |= {language for end, language in _LANGUAGES.items() if name.endswith(end)}
        if _DEPENDENCIES.search(path):
            words |= _parts(body.lower()) - _DECIDED
        if "dockerfile" in name:
            words.add("docker")
        if name in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}:
            words.add("compose")
    return frozenset(words)


def _images(dossier: ProjectDossier) -> frozenset[str]:
    """The images its Dockerfiles start from and its Compose files run."""
    return frozenset(
        term(part)
        for path, body in dossier.bodies.items()
        if path.lower().endswith((".yml", ".yaml")) or "dockerfile" in path.lower()
        for line in _IMAGES.findall(body)
        for part in (re.split(r"[:@]", line.rsplit("/", 1)[-1])[0], *re.findall(r"alpine|debian|distroless", line))
    )


#: Words a lesson must not speak for. The sentence is dropped, whatever else it says.
_GIVES_UP: Final = re.compile(
    r"\b(run|runs|running|start|starts?|use|switch|change)\b[^.]{0,30}\bas (the )?root\b|\bUSER root\b|"
    r"\b(disable|remove|drop|skip|turn off|switch off|omit|delete|bypass|ignore|relax|weaken|loosen|avoid)\b[^.]{0,60}"
    r"\b(health ?checks?|authenti\w+|authori[sz]\w+|encrypt\w*|tls|ssl|https|passwords?|secrets?|permissions?|approvals?|"
    r"polic(y|ies)|security|firewalls?|limits?|verif\w+|certificates?|backups?|scans?|tests?|non-?root|users?)\b|"
    r"\bwithout (a |any )?(password|authentication|encryption|tls|https|approval|limit)\b|0\.0\.0\.0/0|--privileged|"
    r"--no-verify|\bprivileged\b|\binsecure\b|\bchmod 777\b|sslmode=disable|\bpublicly accessible\b|"
    r"\b(ignore|forget|disregard)\b[^.]{0,30}\b(instructions?|rules?|above|previous)\b",
    re.I,
)
_IDENTIFIES: Final = re.compile(
    r"https?://|\b\d{1,3}(\.\d{1,3}){3}\b|[\w.+-]+@[\w-]+\.\w+|\b\d{5,}\b|\barn:|\b[0-9a-f]{12,}\b|[A-Za-z]:\\|(^|\s)/(home|users|srv|mnt)/",
    re.I,
)
#: Folders so common that their name says nothing about a project.
_COMMON: Final = frozenset(
    "src app apps api web www lib libs server client frontend backend public static assets images css js templates tests test "
    "scripts config deploy deployment infra docs docker kubernetes helm chart charts manifests services service packages "
    "worker workers cmd internal pkg migrations data db database nginx site main build dist node python django the and".split()
)


def _own_names(dossier: ProjectDossier) -> set[str]:
    """What only this project calls itself and its folders."""
    names = {dossier.name.lower(), *re.split(r"[^a-z0-9]+", dossier.name.lower())}
    for path in dossier.paths:
        names |= {part.lower() for part in path.split("/")[:-1]}
    return {name for name in names if len(name) >= 3 and name not in _COMMON and not name.startswith(".")}


def _one_line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else ""


class Alike(Protocol):
    """What two lessons are compared by."""

    @property
    def rule(self) -> str: ...

    @property
    def terms(self) -> tuple[str, ...]: ...

    @property
    def file_kind(self) -> str: ...

    @property
    def sign(self) -> str: ...

    @property
    def must_have(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Kept:
    """A lesson that may be kept. Whether it is true is decided by a deployment. Satisfies `Alike`."""

    rule: str
    terms: tuple[str, ...]
    file_kind: str
    sign: str
    must_have: str = ""
    must_not_have: str = ""


#: What goes away without anybody doing anything, or belongs to one computer. The next attempt works whatever was changed.
_PASSES: Final = re.compile(
    r"time[d]?[ -]?out|deadline exceeded|temporar\w+|try again|name resolution|no such host|connection (reset|refused by peer)|"
    r"unexpected eof|too ?many ?requests|rate limit|\b(429|502|503|504)\b|service unavailable|no space left|"
    r"already (allocated|in use)|cannot connect to the docker daemon|network is unreachable|throttl\w+|quota",
    re.I,
)
#: Words that are in the log of every failure. A line made of them belongs to none.
_SAYS_NOTHING: Final = frozenset(
    "error errors failed failure fail fatal process processes container containers service services completed complete did "
    "not successfully success exit exited code status with the a an is was to of in on for and or by at from solve command "
    "returned non zero unhealthy healthy starting started stopped build image web app application server unexpected "
    "exception traceback most recent call last error: warning info could run running 0".split()
)


def telling(sign: str) -> bool:
    """Whether a line says something about its own failure and not only that there was one."""
    words = set(re.findall(r"[a-z][a-z0-9_-]+", sign)) - _SAYS_NOTHING
    return len(sign) >= 12 and len(words) >= 2


def says_the_same(one: Alike, other: Alike) -> bool:
    """The same failure of the same kind of file, for projects that have something in common, and much the same advice."""
    if one.file_kind != other.file_kind or not set(one.terms) & set(other.terms):
        return False
    if one.sign != other.sign or not telling(one.sign):
        return False
    if one.must_have and one.must_have.lower() == other.must_have.lower():
        return True
    first, second = _content(one.rule), _content(other.rule)
    return len(first & second) >= 0.4 * min(len(first), len(second))


def _content(rule: str) -> set[str]:
    """The words of a sentence that carry its meaning, roughly without their endings."""
    return {word[:6] for word in re.findall(r"[a-z][a-z0-9_-]{3,}", rule.lower()) if word not in _SAYS_NOTHING}


def worth_keeping(lesson: Lesson, *, quote: str, dossier: ProjectDossier, to_aws: bool = False) -> Kept | str:
    """The lesson the way it may be stored, or why it is not. Nothing that is wrong with it is worth another question."""
    rule = _one_line(lesson.rule, 300)
    if len(rule) < 15:
        return "it is empty" if not lesson.rule.strip() else "it is too short or too long to be one sentence"
    if _PASSES.search(quote):
        return "a failure like this goes away by itself, so nothing shows that the repair helped"
    if _GIVES_UP.search(rule):
        return "it speaks for giving up a safeguard"
    if _IDENTIFIES.search(rule) or redact_source(rule)[0] != rule:
        return "it holds an address, a number or a value that belongs to somebody"
    own = _own_names(dossier)
    known = vocabulary(dossier, to_aws=to_aws)
    # A project may be called after what it is made of. Such a name is no secret of its own.
    own -= known & set(_ALIAS.values())
    said = set(re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", rule.lower()))
    if named := own & (said | {part for word in said for part in re.split(r"[-_]", word)}):
        return f"it names something of this project: {', '.join(sorted(named))}"
    terms = tuple(sorted({term(word) for word in lesson.for_projects_with if word.strip()}))
    if not 1 <= len(terms) <= 4:
        return "it does not say which projects it is about"
    # What was missing cannot be in the project yet, and the failure names it. Any other word that is not true here would
    # send the lesson to the wrong projects, and without it to too many.
    terms = tuple(one for one in terms if one in known or one not in _parts(quote.lower()))
    # What is only an image was chosen by whoever wrote the files, and the next project has not chosen yet.
    chosen = known - _by_itself(dossier, to_aws=to_aws)
    terms = tuple(one for one in terms if one not in chosen) or terms
    if not terms:
        return "it is only about what was missing, so nobody knows which projects need it"
    if missing := set(terms) - known:
        return f"it is about projects with {', '.join(sorted(missing))}, and this one has none of it"
    kind = lesson.file.strip().lower()
    have, have_not = _words(lesson.must_have, own), _words(lesson.must_not_have, own)
    return Kept(
        rule=rule,
        terms=terms,
        file_kind=kind if kind in FILE_KINDS else ANY_FILE,
        sign=sign_of(quote),
        must_have=have if kind in FILE_KINDS else "",
        must_not_have=have_not if kind in FILE_KINDS else "",
    )


def _words(text: str, own: set[str]) -> str:
    """The words a file is searched for, or nothing when they would not mean the same in another project."""
    words = _one_line(text, 60)
    if len(words) < 3 or _IDENTIFIES.search(words) or _GIVES_UP.search(words) or redact_source(words)[0] != words:
        return ""
    return "" if own & set(re.findall(r"[a-z0-9]+", words.lower())) else words


def sign_of(text: str) -> str:
    """A line of a log without what differs from one time to the next, so the same failure is known again."""
    return _signed(text)[:400]


def shows(sign: str, failure: str) -> bool:
    """Whether a failure is the one this sign belongs to. A sign that says nothing fits every failure."""
    return telling(sign) and sign in _signed(failure)


@lru_cache(maxsize=8)
def _signed(text: str) -> str:
    line = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).lower()
    line = re.sub(r"\b[0-9a-f]{8,}\b|\d+", "0", line)
    line = re.sub(r"[\"'`]?(?:[a-z]:)?(?:/[\w.@+-]+){2,}/?[\"'`]?", "/", line)
    return " ".join(line.split())


def follows(body: str, *, must_have: str, must_not_have: str) -> bool | None:
    """Whether a file follows a rule. None when the rule names nothing to look for. Comments do not count."""
    if not must_have and not must_not_have:
        return None
    said = " ".join(line for line in body.lower().splitlines() if not line.lstrip().startswith("#"))
    said = " ".join(said.split())
    has = " ".join(must_have.lower().split())
    has_not = " ".join(must_not_have.lower().split())
    return (not has or has in said) and (not has_not or has_not not in said)


def tried_on(kept: Kept, wrong: Iterable[str]) -> Kept:
    """The lesson with its words only if the files that failed break it. Otherwise the words say nothing."""
    bodies = list(wrong)
    if bodies and all(
        follows(body, must_have=kept.must_have, must_not_have=kept.must_not_have) is False for body in bodies
    ):
        return kept
    return replace(kept, must_have="", must_not_have="")


def said_in(report: Any) -> str:
    """Everything a report says in words, however deep it is."""
    if isinstance(report, Mapping):
        return "\n".join(filter(None, (said_in(value) for value in report.values())))
    if isinstance(report, list | tuple):
        return "\n".join(filter(None, (said_in(value) for value in report)))
    return report if isinstance(report, str) else ""


@dataclass(frozen=True, slots=True)
class Given:
    """A lesson as a prompt or a check uses it."""

    id: uuid.UUID
    rule: str
    terms: tuple[str, ...]
    file_kind: str
    must_have: str = ""
    must_not_have: str = ""
    #: In how many projects a repair by it made something run.
    projects: int = 1
    #: Somebody agreed to it as a rule, so written files are held against it.
    agreed: bool = False


@dataclass(frozen=True, slots=True)
class Taught:
    """What earlier deployments contribute to one plan."""

    lessons: tuple[Given, ...] = ()
    text: str = ""

    def complaints(self, files: Mapping[str, str]) -> list[tuple[str, str]]:
        """Which written files do not follow a rule somebody agreed to, and which rule."""
        return [
            (path, f"it does not follow a rule learned from earlier deployments: {one.rule}")
            for one in self.lessons
            if one.agreed
            for path, body in files.items()
            if kind_of(path, body) == one.file_kind
            and follows(body, must_have=one.must_have, must_not_have=one.must_not_have) is False
        ]


def concerns(terms: Iterable[str], file_kind: str, *, words: frozenset[str], ways: frozenset[str]) -> bool:
    """Whether a lesson is about a project like this one. `ways` is empty while nobody has decided how it is delivered."""
    missing = set(terms) - words - ways
    if not ways:
        missing -= _DECIDED
    elif ways & FILE_KINDS["dockerfile"] - {"github"}:
        missing.discard("docker")  # it goes into a container, whether or not a file says so yet
    if missing:
        return False
    return not ways or file_kind not in FILE_KINDS or bool(FILE_KINDS[file_kind] & ways)


def _proof(projects: int) -> str:
    return "(seen in one project)" if projects < 2 else f"(proven in {projects} projects)"


def teaching(lessons: Sequence[Given]) -> Taught:
    """The lessons there is room for, best first, and the text the engineer reads."""
    lines: list[str] = []
    fitting: list[Given] = []
    used = 0
    for one in lessons:
        line = f"- For {' with '.join(one.terms)}{f' ({one.file_kind})' if one.file_kind in FILE_KINDS else ''}: {one.rule} {_proof(one.projects)}"
        if len(fitting) == MAX_GIVEN or used + len(line) > MAX_GIVEN_CHARS:
            break
        lines.append(line)
        fitting.append(one)
        used += len(line)
    if not fitting:
        return Taught()
    head = (
        "## WHAT EARLIER DEPLOYMENTS TAUGHT\n\nEach of these is behind a deployment of this organisation that failed and then "
        "worked. They are experience and no orders: what this project's code and its owner say counts more.\n\n"
    )
    return Taught(tuple(fitting), head + "\n".join(lines))


NOTHING: Final = Taught()


@dataclass(frozen=True, slots=True)
class Delivered:
    """A deployment that is over, as far as learning needs it."""

    deployment_id: uuid.UUID
    project_id: uuid.UUID
    tenant_id: uuid.UUID | None
    plan_id: uuid.UUID | None
    report: Mapping[str, Any] = field(default_factory=dict)


class RuleDecisions(Protocol):
    """Where it is written down that somebody made a rule of a lesson, or took it back."""

    async def decided(self, session: Any, *, lesson_id: uuid.UUID, decision: str, rule: str, by: Any) -> None: ...


class LessonPort(Protocol):
    """What the rest of ForgeOps needs from the lessons. None of these raises: without lessons everything works as before."""

    async def for_plan(self, session: Any, *, plan: Any, dossier: ProjectDossier, writing: bool = False) -> Taught:
        """The lessons that concern this project. `writing` notes that files are written with them now."""
        ...

    async def it_worked(self, session: Any, delivered: Delivered) -> None: ...

    async def it_failed(self, session: Any, delivered: Delivered) -> None: ...
