# SPDX-License-Identifier: Apache-2.0
"""Everything known about a project, in the form an engineer reads before deciding anything.

A deployment decision made from a handful of excerpts is a guess, so this carries the whole tree, the facts a
deployment turns on with the line each was read from, and as many file bodies as the budget holds. What does not
fit is named rather than dropped: a reader who is not told that something is missing assumes it does not exist.

Bodies come from `file_contents`, which holds redacted text only. Environment variables are recorded by NAME.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .node_facts import lock_beside, locked_names, not_in_the_lock

#: A body larger than this is described, never loaded: no reader needs a megabyte of one file.
MAX_BODY_BYTES: Final = 400_000
#: Beyond this many paths the listing is grouped by directory, so a folder of images cannot crowd out the code.
MAX_LISTED_PATHS: Final = 900
#: How many places are quoted for one fact.
_PLACES_PER_FACT: Final = 3


@dataclass(frozen=True, slots=True)
class ProjectFile:
    path: str
    size_bytes: int
    content_hash: str
    #: `None` when the file is indexed but its text is not available.
    body: str | None = None
    #: The stored text differs from the bytes on disk, because something in it was redacted.
    redacted: bool = False


@dataclass(frozen=True, slots=True)
class SkippedFile:
    """A file that exists and was not read. Model weights are the case that matters most."""

    path: str
    size_bytes: int
    reason: str


@dataclass(frozen=True, slots=True)
class Fact:
    kind: str
    value: str
    path: str
    line: int | None
    quote: str


# ─── what a fact looks like in source ─────────────────────────────────────────

_PORT: Final = (
    # listen(3000) / listen(process.env.PORT || 3000) / ListenAndServe(":8080"
    re.compile(r"\blisten(?:AndServe(?:TLS)?)?\s*\(\s*(?:[^\n,()]*?(?:\|\||\?\?|:)\s*)?[\"'`:]*(\d{2,5})\b", re.I),
    # port=8000, port: 8000, PORT = Number(process.env.PORT ?? 8000), server.port=9090
    re.compile(
        r"\b(?:[\w.]*[_.\-])?port\b[\"']?\s*(?:=|:|=>)\s*(?:[^\n;,]*?(?:\|\||\?\?|,|\()\s*)?[\"'`]?(\d{2,5})\b", re.I
    ),
    re.compile(r"--port[ =](\d{2,5})\b"),
    re.compile(r"(?:getenv|environ\.get|Getenv|env\.get)\(\s*[\"'][A-Z_]*PORT[\"']\s*,\s*[\"']?(\d{2,5})"),
    re.compile(r"^\s*EXPOSE\s+(\d{2,5})", re.M | re.I),
    re.compile(r"UseUrls\([\"']https?://[^:\"']+:(\d{2,5})"),
    re.compile(r"\bbind(?:_addr)?\b[^\n]{0,40}?[:\"'](\d{4,5})[\"']"),
)
_ENV: Final = (
    re.compile(r"process\.env\.([A-Za-z_]\w*)"),
    re.compile(r"process\.env\[\s*[\"']([A-Za-z_]\w*)[\"']"),
    re.compile(r"import\.meta\.env\.([A-Za-z_]\w*)"),
    re.compile(r"(?:os\.)?environ(?:\.get\(|\[)\s*[\"']([A-Za-z_]\w*)[\"']"),
    re.compile(r"\b(?:getenv|Getenv|LookupEnv|GetEnvironmentVariable)\(\s*[\"']([A-Za-z_]\w*)[\"']"),
    re.compile(r"\benv::var(?:_os)?\(\s*\"([A-Za-z_]\w*)\""),
    re.compile(r"\bENV(?:\.fetch\(|\[)\s*[\"']([A-Za-z_]\w*)[\"']"),
    re.compile(r"\benv\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
)
_DATASTORE: Final[Mapping[str, re.Pattern[str]]] = {
    "PostgreSQL": re.compile(
        r"postgres(?:ql)?(?:\+\w+)?://|\bpsycopg|\basyncpg\b|[\"'](?:pg|postgres)[\"']\s*[:,)]|jackc/pgx|lib/pq|tokio-postgres|"
        r"\bNpgsql|org\.postgresql|provider\s*=\s*\"postgresql\"",
        re.I,
    ),
    "MySQL or MariaDB": re.compile(
        r"(?:mysql|mariadb)(?:\+\w+)?://|\bpymysql\b|\bmysqlclient\b|[\"']mysql2?[\"']\s*[:,)]|go-sql-driver/mysql|mysql-connector",
        re.I,
    ),
    "MongoDB": re.compile(r"mongodb(?:\+srv)?://|\bpymongo\b|[\"'](?:mongoose|mongodb)[\"']\s*[:,)]|mongo-driver", re.I),
    "Redis": re.compile(
        r"rediss?://|[\"'](?:ioredis|redis)[\"']\s*[:,)]|^\s*(?:import|from) redis\b|^redis(?:\[|[=<>~!])|go-redis|\bjedis\b|"
        r"StackExchange\.Redis",
        re.I | re.M,
    ),
    "SQLite": re.compile(r"sqlite(?:\+\w+)?://|\bbetter-sqlite3\b|\bimport sqlite3\b|mattn/go-sqlite3|provider\s*=\s*\"sqlite\"", re.I),
    "RabbitMQ": re.compile(r"amqps?://|\bpika\b|\bamqplib\b|amqp091-go", re.I),
    "Kafka": re.compile(r"\bkafkajs\b|\bkafka-python\b|confluent[_-]kafka|segmentio/kafka-go|spring-kafka", re.I),
    "Elasticsearch or OpenSearch": re.compile(r"\belasticsearch\b|\bopensearch(?:-py)?\b", re.I),
    "object storage": re.compile(r"@aws-sdk/client-s3|\bs3://|boto3\.(?:client|resource)\([\"']s3|google-cloud-storage|\bminio\b", re.I),
    "vector database": re.compile(r"\bpgvector\b|\bqdrant|\bweaviate|\bpinecone\b|\bchromadb\b|\bpymilvus\b|\bfaiss", re.I),
}  # fmt: skip
_BACKGROUND: Final = re.compile(
    r"\b(celery|bullmq|node-cron|apscheduler|sidekiq|dramatiq|arq|rq|temporalio|agenda|quartz|hangfire|airflow|prefect|dagster)\b",
    re.I,
)
_WEBSOCKET: Final = re.compile(
    r"\b(socket\.io|websockets?|WebSocketServer|gorilla/websocket|signalr|actioncable)\b", re.I
)
_HEALTH: Final = re.compile(
    r"[\"'`](/(?:[\w-]+/)*(?:health|healthz|healthcheck|readyz|ready|readiness|livez|live|liveness|ping|status)/?)[\"'`]"
)
_MIGRATION: Final = re.compile(
    r"\b(alembic|prisma migrate|knex(?:js)? migrate|flyway|liquibase|manage\.py migrate|db:migrate|sequelize-cli|typeorm migration|"
    r"golang-migrate|drizzle-kit|artisan migrate|dotnet ef)\b",
    re.I,
)
_ML_LIBRARY: Final = re.compile(
    r"\b(torch|tensorflow|keras|transformers|diffusers|sentence-transformers|scikit-learn|sklearn|xgboost|lightgbm|catboost|onnxruntime|"
    r"onnx|mlflow|vllm|bentoml|ray\[serve\]|torchserve|triton|jax|llama-cpp-python|peft|accelerate|spacy|gradio|streamlit)\b"
)
#: One library under two names: installed as one, imported as the other.
_SAME_THING: Final[Mapping[str, str]] = {"sklearn": "scikit-learn"}
_GPU: Final = re.compile(
    r"[\"'](cuda|mps)(?::\d+)?[\"']|\b(cuda)\.is_available|\b(nvidia-smi|gpus|CUDA_VISIBLE_DEVICES)\b"
)
_LOCAL_STATE: Final = re.compile(
    r"\bmulter\(\s*\{\s*dest|\bfs\.(?:writeFile|createWriteStream|appendFile)|\bopen\([^)\n]*[\"'][wa]b?\+?[\"']|\bMEDIA_ROOT\b|\bUPLOAD_FOLDER\b"
)

#: Lower-case fragments, one of which must be present before the expression above is worth running. Most files contain
#: none of them, and a substring test costs a hundredth of a search.
_NEEDLES: Final[Mapping[str, tuple[str, ...]]] = {
    "port": ("port", "listen", "expose", "useurls", "bind"),
    "env": ("env", "getenv"),
    "PostgreSQL": ("postgres", "psycopg", "asyncpg", "pg", "npgsql"),
    "MySQL or MariaDB": ("mysql", "mariadb"),
    "MongoDB": ("mongo",),
    "Redis": ("redis",),
    "SQLite": ("sqlite",),
    "RabbitMQ": ("amqp", "pika"),
    "Kafka": ("kafka",),
    "Elasticsearch or OpenSearch": ("elasticsearch", "opensearch"),
    "object storage": ("s3", "google-cloud-storage", "minio"),
    "vector database": ("pgvector", "qdrant", "weaviate", "pinecone", "chromadb", "pymilvus", "faiss"),
    "background_work": (
        "celery", "bullmq", "cron", "scheduler", "sidekiq", "dramatiq", "arq", "rq", "temporalio", "agenda", "quartz", "hangfire",
        "airflow", "prefect", "dagster",
    ),
    "websocket": ("socket", "signalr", "actioncable"),
    "health_route": ("health", "ready", "readiness", "live", "ping", "status"),
    "migration": ("alembic", "migrat", "flyway", "liquibase", "sequelize-cli", "drizzle-kit", "dotnet ef"),
    "ml_library": (
        "torch", "tensorflow", "keras", "transformers", "diffusers", "sklearn", "scikit", "xgboost", "lightgbm", "catboost", "onnx", "mlflow",
        "vllm", "bentoml", "ray[", "triton", "jax", "llama", "peft", "accelerate", "spacy", "gradio", "streamlit",
    ),
    "gpu": ("cuda", "mps", "nvidia", "gpus"),
    "local_state": ("multer", "fs.", "open(", "media_root", "upload_folder"),
}  # fmt: skip
#: Above this a file is data rather than code.
_MAX_FACT_BODY: Final = 300_000

_RUNTIME_PINS: Final = (
    ("package.json", re.compile(r"\"node\"\s*:\s*\"([^\"]+)\"")),
    ("package.json", re.compile(r"\"packageManager\"\s*:\s*\"([^\"]+)\"")),
    ("pyproject.toml", re.compile(r"requires-python\s*=\s*[\"']([^\"']+)[\"']")),
    ("go.mod", re.compile(r"^(go \d[\d.]*)", re.M)),
    ("cargo.toml", re.compile(r"rust-version\s*=\s*\"([^\"]+)\"")),
    ("pom.xml", re.compile(r"<(?:java\.version|maven\.compiler\.(?:source|release))>([^<]+)<")),
    (".csproj", re.compile(r"<TargetFrameworks?>([^<]+)<")),
    ("composer.json", re.compile(r"\"php\"\s*:\s*\"([^\"]+)\"")),
    ("gemfile", re.compile(r"^\s*ruby\s+[\"']([^\"']+)[\"']", re.M)),
)
_PIN_FILES: Final = (
    ".nvmrc",
    ".node-version",
    ".python-version",
    ".ruby-version",
    ".java-version",
    ".tool-versions",
    "runtime.txt",
    "rust-toolchain",
)
_WEIGHTS: Final = (
    ".pt",
    ".pth",
    ".onnx",
    ".safetensors",
    ".gguf",
    ".h5",
    ".keras",
    ".pkl",
    ".joblib",
    ".ckpt",
    ".tflite",
    ".pb",
    ".mlmodel",
)

# ─── which file is which ──────────────────────────────────────────────────────

_LOCKFILES: Final = frozenset(
    {
        "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb", "poetry.lock", "uv.lock",
        "pipfile.lock", "cargo.lock", "composer.lock", "gemfile.lock", "go.sum", "packages.lock.json", "mix.lock", "pubspec.lock",
        "flake.lock",
    }
)  # fmt: skip
_MANIFESTS: Final = re.compile(
    r"(?:^|/)(?:package\.json|pnpm-workspace\.yaml|turbo\.json|nx\.json|lerna\.json|pyproject\.toml|requirements[\w.-]*\.txt|setup\.(?:py|cfg)|"
    r"pipfile|environment\.ya?ml|go\.(?:mod|work)|cargo\.toml|pom\.xml|build\.gradle(?:\.kts)?|settings\.gradle(?:\.kts)?|composer\.json|"
    r"gemfile|mix\.exs|pubspec\.yaml|cmakelists\.txt|makefile|justfile|taskfile\.ya?ml|deno\.jsonc?|[^/]+\.(?:csproj|fsproj|sln)|"
    r"(?:next|vite|nuxt|svelte|astro|remix|angular|webpack|rollup|tsup|expo)\.?config\.[cm]?[jt]s|angular\.json|app\.json|tsconfig\.json|"
    r"\.nvmrc|\.node-version|\.python-version|\.ruby-version|\.tool-versions|\.npmrc|\.yarnrc\.yml)$",
    re.I,
)
_CONFIG: Final = re.compile(
    r"(?:^|/)(?:\.env[\w.-]*|[\w-]*(?:settings|config|configuration)[\w-]*\.\w+|appsettings[\w.]*\.json|application[\w-]*\.(?:ya?ml|properties)|readme[\w.-]*)$",
    re.I,
)
_DEPLOY_PATH: Final = re.compile(
    r"(?:^|/)(?:[\w.-]*dockerfile[\w.-]*|containerfile|\.dockerignore|(?:docker-)?compose[\w.-]*\.ya?ml|procfile|jenkinsfile|vercel\.json|netlify\.toml|"
    r"fly\.toml|render\.yaml|railway\.(?:json|toml)|app\.yaml|cloudbuild\.yaml|serverless\.ya?ml|skaffold\.yaml|helmfile\.yaml|chart\.yaml|values[\w.-]*\.yaml|"
    r"nginx[\w.-]*\.conf|caddyfile|\.gitlab-ci\.yml|azure-pipelines\.yml|buildspec\.yml|template\.yaml)$|"
    r"(?:^|/)\.github/workflows/|(?:^|/)\.circleci/|\.(?:tf|tofu|tfvars|bicep|hcl)$",
    re.I,
)
_DEPLOY_BODY: Final = re.compile(
    r"\A(?:\s*#[^\n]*\n)*\s*FROM\s+\S+|^apiVersion:\s*\S+[\s\S]{0,400}^kind:\s*\w+|^services:\s*\n\s+[\w-]+:\s*\n\s+(?:image|build):",
    re.M,
)
_TEST: Final = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|e2e|fixtures|mocks?|examples?|docs?)/|(?:[._-](?:test|spec)|_test)\.\w+$|(?:^|/)(?:test_|conftest)[\w-]*\.py$",
    re.I,
)
_PROSE: Final = re.compile(
    r"\.(?:md|mdx|rst|txt|adoc|css|scss|sass|less|svg|html?|snap|csv|tsv|ipynb|po|map)$|(?:^|/)licen[cs]e", re.I
)
_GENERATED: Final = re.compile(r"\.min\.(?:js|css)$|(?:^|/)(?:dist|build|out|coverage|vendor|\.next)/", re.I)


_BY_KIND: Final[Mapping[str, tuple[re.Pattern[str], ...]]] = {
    "env": _ENV,
    "background_work": (_BACKGROUND,),
    "websocket": (_WEBSOCKET,),
    "health_route": (_HEALTH,),
    "migration": (_MIGRATION,),
    "ml_library": (_ML_LIBRARY,),
    "gpu": (_GPU,),
    "local_state": (_LOCAL_STATE,),
}


def is_test_path(path: str) -> bool:
    return bool(_TEST.search(path))


def is_lockfile(path: str) -> bool:
    return path.rsplit("/", 1)[-1].lower() in _LOCKFILES


def looks_like_deployment_file(path: str, body: str | None) -> bool:
    """By name OR by content, so a project's own naming is respected.

    Content is consulted only for a file that is configuration by its extension, or has none: a Python module holding
    a manifest in a string is source code, and a fixture is not how this project is deployed.
    """
    if is_test_path(path):
        return False
    if _DEPLOY_PATH.search(path):
        return True
    extension = path.rpartition("/")[2].rpartition(".")
    configuration = (
        not extension[1] or not extension[0] or extension[2].lower() in {"yaml", "yml", "json", "conf", "tpl"}
    )
    return bool(configuration and body and len(body) < 200_000 and _DEPLOY_BODY.search(body))


def _line_at(body: str, offset: int) -> tuple[int, str]:
    start = body.rfind("\n", 0, offset) + 1
    end = body.find("\n", offset)
    return body.count("\n", 0, offset) + 1, body[start : end if end != -1 else len(body)].strip()[:160]


def scan_facts(
    files: Mapping[str, str], skipped: Iterable[SkippedFile] = (), locks: Mapping[str, frozenset[str]] | None = None
) -> tuple[Fact, ...]:
    """The facts a deployment turns on, each with the line it was read from.

    Tests, documentation, lockfiles and build output are not read: a port in a fixture is not the application's
    port, and a wrong fact with a line number is more persuasive than no fact.
    """
    found: dict[tuple[str, str], list[Fact]] = defaultdict(list)

    def add(kind: str, value: str, path: str, line: int | None, quote: str) -> None:
        places: list[Fact] = found[(kind, value)]
        if len(places) < _PLACES_PER_FACT and not any(p.path == path and p.line == line for p in places):
            places.append(Fact(kind, value, path, line, quote))

    def each(kind: str, patterns: Iterable[re.Pattern[str]], path: str, body: str) -> None:
        for pattern in patterns:
            for match in pattern.finditer(body):
                value = next((g for g in match.groups() if g), match.group(0)).strip()
                line, quote = _line_at(body, match.start(match.lastindex or 0))
                add(kind, _SAME_THING.get(value, value), path, line, quote)

    for path in sorted(files):
        body = files[path]
        name = path.rsplit("/", 1)[-1].lower()
        if not body or len(body) > _MAX_FACT_BODY or is_lockfile(path) or _GENERATED.search(path) or is_test_path(path):
            continue
        if "\x00" in body or body.count("\ufffd") > 8:
            continue  # binary data that was decoded as text
        if name in _PIN_FILES:
            add("runtime_version", body.strip().splitlines()[0][:80], path, 1, body.strip().splitlines()[0][:160])
            continue
        for suffix, pattern in _RUNTIME_PINS:
            if name.endswith(suffix):
                each("runtime_version", (pattern,), path, body)
        if name == "package.json":
            _scripts(path, body, add)
        manifest = bool(_MANIFESTS.search(path))
        if _PROSE.search(path) and not manifest:
            continue
        lowered = body.lower()

        def mentions(name: str, haystack: str = lowered) -> bool:
            return any(needle in haystack for needle in _NEEDLES[name])

        if mentions("port"):
            for port, offset in _ports(body):
                line, quote = _line_at(body, offset)
                add("port", port, path, line, quote)
        for store, pattern in _DATASTORE.items():
            if mentions(store) and (match := pattern.search(body)):
                line, quote = _line_at(body, match.start())
                add("datastore", store, path, line, quote)
        for kind, patterns in _BY_KIND.items():
            if kind == "ml_library" and not (manifest or path.endswith((".py", ".r", ".jl"))):
                continue
            if mentions(kind):
                each(kind, patterns, path, body)

    for path in sorted(p for p in files if p.rsplit("/", 1)[-1] == "package.json" and not is_test_path(p)):
        lock = lock_beside(path)
        if absent := not_in_the_lock(files[path], (locks or {}).get(lock, frozenset())):
            shown = ", ".join(absent[:12]) + (f" and {len(absent) - 12} more" if len(absent) > 12 else "")
            told = (
                f"{path} asks for {shown}, and {lock} does not have it, so `npm ci` fails there and `npm install` works"
            )
            add("lockfile_out_of_date", told, lock, None, "")
    for item in skipped:
        if item.path.lower().endswith(_WEIGHTS):
            add("model_weights", item.path, item.path, None, f"{human_size(item.size_bytes)}, {item.reason}")
    return tuple(fact for key in sorted(found) for fact in found[key])


def _ports(body: str) -> Iterable[tuple[str, int]]:
    seen: set[tuple[str, int]] = set()
    for pattern in _PORT:
        for match in pattern.finditer(body):
            port = match.group(1)
            key = (port, body.count("\n", 0, match.start(1)))
            if 80 <= int(port) <= 65535 and key not in seen:
                seen.add(key)
                yield port, match.start(1)


def _scripts(path: str, body: str, add: Any) -> None:
    try:
        scripts = json.loads(body).get("scripts")
    except (ValueError, AttributeError):
        return
    if not isinstance(scripts, dict):
        return
    for name, command in scripts.items():
        offset = body.find(f'"{name}"')
        line, quote = _line_at(body, max(offset, 0))
        add("script", f"{name}: {command}"[:200], path, line, quote)


def human_size(size: int) -> str:
    amount = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if amount < 1024 or unit == "GB":
            return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{size} B"


# ─── the dossier ──────────────────────────────────────────────────────────────

_FACT_TITLES: Final[Mapping[str, str]] = {
    "script": "Scripts",
    "runtime_version": "Runtime versions the project pins",
    "port": "Ports",
    "health_route": "Health or status routes",
    "env": "Environment variables read by the code",
    "datastore": "Datastores and services it talks to",
    "migration": "Database migrations",
    "background_work": "Background work and schedulers",
    "websocket": "Long-lived connections",
    "local_state": "Writes to the local disk",
    "ml_library": "Machine-learning libraries",
    "model_weights": "Model weights",
    "gpu": "GPU use",
}


@dataclass(frozen=True)
class ProjectDossier:
    name: str
    files: tuple[ProjectFile, ...]
    skipped: tuple[SkippedFile, ...] = ()
    repo_url: str | None = None
    workspace: str | None = None
    inventory: Mapping[str, Any] = field(default_factory=dict)
    #: What the lock files hold that are too large to be read by a model. They are hundreds of kilobytes as a rule.
    large_locks: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @cached_property
    def locks(self) -> dict[str, frozenset[str]]:
        """The packages in each `package-lock.json`, whatever its size."""
        small = {p: locked_names(b) for p, b in self.bodies.items() if p.rsplit("/", 1)[-1] == "package-lock.json"}
        return {**self.large_locks, **small}

    @cached_property
    def by_path(self) -> dict[str, ProjectFile]:
        return {f.path: f for f in self.files}

    @cached_property
    def bodies(self) -> dict[str, str]:
        return {f.path: f.body for f in self.files if f.body is not None}

    @cached_property
    def paths(self) -> frozenset[str]:
        return frozenset(f.path for f in self.files) | frozenset(s.path for s in self.skipped)

    @cached_property
    def facts(self) -> tuple[Fact, ...]:
        return scan_facts(self.bodies, self.skipped, self.locks)

    @cached_property
    def fingerprint(self) -> str:
        """Same project, same value; used to say that a plan was made against an older version of the code."""
        return _fingerprint((f.path, f.content_hash) for f in self.files)

    @cached_property
    def deployment_files(self) -> tuple[str, ...]:
        """What already exists for deploying this project, whatever it is named."""
        return tuple(
            f.path for f in self.files if not is_lockfile(f.path) and looks_like_deployment_file(f.path, f.body)
        )

    def locate(self, path: str, quote: str) -> int | None:
        """The line `quote` starts on, or None when the file does not contain it.

        Whitespace is ignored, because a model reproduces the words of a line more faithfully than its spacing.
        """
        body = self.bodies.get(path)
        wanted = re.sub(r"\s+", "", quote)
        if not body or not wanted:
            return None
        kept: list[int] = []
        squeezed: list[str] = []
        for index, char in enumerate(body):
            if not char.isspace():
                kept.append(index)
                squeezed.append(char)
        at = "".join(squeezed).find(wanted)
        return None if at == -1 else body.count("\n", 0, kept[at]) + 1

    # ── the text a model reads ────────────────────────────────────────────────

    def render(self, *, budget_chars: int = 240_000, focus: Sequence[str] = ()) -> str:
        """The whole project as text, within `budget_chars`. Paths in `focus` are quoted before anything else."""
        head = "\n".join([*self._overview(), "", *self._listing(), "", *self._fact_lines()])
        if len(head) > budget_chars:
            return head[: budget_chars - 60].rstrip() + "\n[... the listing itself did not fit and was cut here]"
        return head + self._quoted(budget_chars - len(head), focus)

    def _overview(self) -> list[str]:
        inventory = self.inventory
        frameworks = [
            " ".join(str(part) for part in (f.get("name"), f.get("version")) if part)
            for f in inventory.get("frameworks") or []
            if isinstance(f, Mapping)
        ]
        lines = [
            f"# PROJECT: {self.name}",
            f"{len(self.files) + len(self.skipped)} files, {human_size(sum(f.size_bytes for f in (*self.files, *self.skipped)))} in total.",
        ]
        if self.repo_url:
            lines.append(f"Repository: {self.repo_url}")
        for label, values in (
            ("Languages", inventory.get("languages")),
            ("Frameworks", frameworks),
            ("Package managers", inventory.get("package_managers")),
        ):
            if values:
                lines.append(f"{label}: {', '.join(sorted({str(v) for v in values}))}")
        existing = self.deployment_files
        lines.append(f"Deployment files it already has: {', '.join(existing) if existing else 'none'}")
        return lines

    def _listing(self) -> list[str]:
        sizes = {f.path: f.size_bytes for f in self.files}
        lines = ["## EVERY FILE"]
        if len(sizes) <= MAX_LISTED_PATHS:
            lines += [f"{path} ({human_size(size)})" for path, size in sorted(sizes.items())]
        else:
            groups: dict[str, list[str]] = defaultdict(list)
            for path in sizes:
                groups[path.rpartition("/")[0]].append(path)
            # The largest directories are summarised first, until what remains can be listed in full.
            summarised: set[str] = set()
            remaining = len(sizes)
            for directory, members in sorted(groups.items(), key=lambda item: -len(item[1])):
                if remaining <= MAX_LISTED_PATHS:
                    break
                summarised.add(directory)
                remaining -= len(members)
            for directory in sorted(groups):
                members = groups[directory]
                if directory in summarised:
                    kinds = Counter(
                        m.rpartition(".")[2] if "." in m.rpartition("/")[2] else "no extension" for m in members
                    )
                    detail = ", ".join(f"{count} {kind}" for kind, count in kinds.most_common(4))
                    lines.append(f"{directory or '.'}/ ({len(members)} files: {detail})")
                    lines += [f"{m} ({human_size(sizes[m])})" for m in sorted(members) if m in self._ranked_first]
                else:
                    lines += [f"{m} ({human_size(sizes[m])})" for m in sorted(members)]
        if self.skipped:
            lines += ["", "## FILES THAT EXIST BUT WERE NOT READ"]
            for item in sorted(self.skipped, key=lambda s: -s.size_bytes)[:120]:
                lines.append(f"{item.path} ({human_size(item.size_bytes)}, {item.reason})")
            if len(self.skipped) > 120:
                lines.append(f"... and {len(self.skipped) - 120} more")
        return lines

    def _fact_lines(self) -> list[str]:
        lines = ["## FACTS FOUND IN THE CODE"]
        by_kind: dict[str, dict[str, list[Fact]]] = defaultdict(lambda: defaultdict(list))
        for fact in self.facts:
            by_kind[fact.kind][fact.value].append(fact)
        for kind, title in _FACT_TITLES.items():
            if not (values := by_kind.get(kind)):
                continue
            lines.append(f"{title}:")
            for value, places in list(values.items())[:60]:
                where = "; ".join(f"{p.path}:{p.line}" if p.line else p.path for p in places)
                quote = "" if kind in {"script", "env"} else f"  `{places[0].quote}`"
                lines.append(f"  - {value} ({where}){quote}")
        if len(lines) == 1:
            lines.append("None were recognised. Read the files below.")
        return lines

    @cached_property
    def _ranked_first(self) -> frozenset[str]:
        return frozenset(path for path in self.bodies if self._rank(path)[0] <= 2)

    @cached_property
    def _fact_paths(self) -> frozenset[str]:
        return frozenset(f.path for f in self.facts if f.kind not in {"env", "script"})

    def _rank(self, path: str) -> tuple[int, int, str]:
        """Lower is read sooner: what already deploys it, what builds it, what runs, then everything else."""
        depth = path.count("/")
        if looks_like_deployment_file(path, self.bodies.get(path)):
            return (0, depth, path)
        if _MANIFESTS.search(path):
            return (1, depth, path)
        if is_test_path(path):
            return (6, depth, path)
        if path in set(self.inventory.get("entry_points") or ()) or path in self._fact_paths:
            return (2, depth, path)
        if _CONFIG.search(path):
            return (3, depth, path)
        if _PROSE.search(path):
            return (7, depth, path)
        return (4, depth, path)

    def _quoted(self, budget: int, focus: Sequence[str]) -> str:
        wanted = [p for p in self.bodies if not is_lockfile(p) and not _GENERATED.search(p)]
        first = {path: index for index, path in enumerate(focus)}
        order = sorted(wanted, key=lambda p: ((-1, first[p], p) if p in first else self._rank(p)))
        parts: list[str] = ["\n\n## FILE CONTENTS\n"]
        # Room for the line that says how many were left out.
        left = budget - len(parts[0]) - 160
        omitted: list[str] = []
        for path in order:
            body = self.bodies[path].rstrip()
            fence = _fence(body)
            block = f"\n### {path}\n{fence}\n{body}\n{fence}\n"
            if len(block) <= left:
                parts.append(block)
                left -= len(block)
                continue
            if self._rank(path)[0] <= 4 and left > 2_000:
                kept, dropped = _head(body, min(left - 200, 24_000))
                block = f"\n### {path}\n{fence}\n{kept}\n{fence}\n[... {dropped} more lines not shown]\n"
                if kept and len(block) <= left:
                    parts.append(block)
                    left -= len(block)
                    continue
            omitted.append(path)
        if omitted:
            parts.append(
                f"\n[{len(omitted)} further files are not shown. Every one of them is in the listing above.]\n"
            )
        return "".join(parts)


def _fence(body: str) -> str:
    """A code fence longer than any inside `body`, so a file cannot end its own quotation and speak as the prompt."""
    longest = max((len(run) for run in re.findall(r"`{3,}", body)), default=2)
    return "`" * max(3, longest + 1)


def _head(body: str, limit: int) -> tuple[str, int]:
    lines = body.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > limit:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept), len(lines) - len(kept)


def _fingerprint(files: Iterable[tuple[str, str]]) -> str:
    # OpenTofu writes its lock file while a deployment is worked out. That is no change to the project.
    counted = ((path, content) for path, content in files if not path.endswith(".terraform.lock.hcl"))
    joined = "\n".join(sorted(f"{path}\0{content_hash}" for path, content_hash in counted))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


async def project_fingerprint(
    session: AsyncSession, *, project_id: uuid.UUID, without: Collection[str] = ()
) -> str | None:
    """`ProjectDossier.fingerprint` without reading a single file body. None when the project was never scanned.

    `without` names files that do not count.
    """
    rows = (
        await session.execute(text("SELECT path, content_hash FROM file_tree WHERE project_id = :p"), {"p": project_id})
    ).all()
    known = ((str(row[0]).replace("\\", "/"), str(row[1])) for row in rows)
    return _fingerprint((path, content) for path, content in known if path not in without) if rows else None


def _is_garbled(body: str) -> bool:
    """A picture or a PDF that was decoded as text. A source file in an old encoding has a few such signs, not a sixth."""
    return "\x00" in body or body.count("\ufffd") > max(8, len(body) // 6)


def build_dossier(
    *,
    name: str,
    files: Iterable[ProjectFile],
    skipped: Iterable[SkippedFile] = (),
    repo_url: str | None = None,
    workspace: str | None = None,
    inventory: Mapping[str, Any] | None = None,
    large_locks: Mapping[str, frozenset[str]] | None = None,
) -> ProjectDossier:
    return ProjectDossier(
        name=name,
        # Projects that were scanned by an early version have their pictures stored as text.
        files=tuple(
            replace(f, body=None) if f.body and _is_garbled(f.body) else f for f in sorted(files, key=lambda f: f.path)
        ),
        skipped=tuple(skipped),
        repo_url=repo_url,
        workspace=workspace,
        inventory=dict(inventory or {}),
        large_locks=dict(large_locks or {}),
    )


async def load_project_dossier(session: AsyncSession, *, project_id: uuid.UUID) -> ProjectDossier | None:
    """The dossier for an indexed project, or None when it has never been scanned."""
    project = (
        (await session.execute(text("SELECT name, repo_url, path FROM projects WHERE id = :p"), {"p": project_id}))
        .mappings()
        .first()
    )
    if project is None:
        return None
    rows = (
        await session.execute(
            text(
                "SELECT f.path, f.size_bytes, f.content_hash, "
                "CASE WHEN octet_length(c.content) <= :cap THEN c.content END, COALESCE(c.redaction_count, 0) "
                "FROM file_tree f LEFT JOIN file_contents c ON c.file_id = f.id WHERE f.project_id = :p ORDER BY f.path"
            ),
            {"p": project_id, "cap": MAX_BODY_BYTES},
        )
    ).all()
    if not rows:
        return None
    inventory = (
        await session.execute(
            text("SELECT inventory FROM analysis_reports WHERE project_id = :p ORDER BY created_at DESC LIMIT 1"),
            {"p": project_id},
        )
    ).scalar_one_or_none() or {}
    large = await session.execute(
        text(
            "SELECT f.path, c.content FROM file_tree f JOIN file_contents c ON c.file_id = f.id WHERE f.project_id = :p "
            "AND f.path ~ '(^|/)package-lock\\.json$' AND octet_length(c.content) > :cap LIMIT 8"
        ),
        {"p": project_id, "cap": MAX_BODY_BYTES},
    )
    return build_dossier(
        large_locks={str(row.path).replace("\\", "/"): locked_names(row.content) for row in large},
        name=str(project["name"]),
        repo_url=project["repo_url"],
        workspace=project["path"],
        files=[
            ProjectFile(
                path=str(row[0]).replace("\\", "/"),
                size_bytes=int(row[1] or 0),
                content_hash=str(row[2]),
                body=row[3],
                redacted=int(row[4]) > 0,
            )
            for row in rows
        ],
        skipped=[
            SkippedFile(
                path=str(s["path"]), size_bytes=int(s.get("size_bytes") or 0), reason=str(s.get("reason") or "not read")
            )
            for s in inventory.get("skipped") or []
            if isinstance(s, Mapping) and s.get("path")
        ],
        inventory=inventory,
    )
