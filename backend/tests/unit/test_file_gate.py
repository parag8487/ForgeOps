# SPDX-License-Identifier: Apache-2.0
"""Generated files are judged by what they are and by the project, never by what they are called."""

from __future__ import annotations

import pytest
from src.core.node_facts import above_every_prompt
from src.core.plan_contract import DeliverySettings, DeliveryStep
from src.core.project_dossier import ProjectDossier, ProjectFile, build_dossier
from src.generation.gate import artifact_kind, check_files, put_right
from src.generation.service import WritingOrder

from tests import synthetic_secrets

PACKAGE = '{"name":"shop","scripts":{"start":"node server.js","build":"tsc"},"devDependencies":{"typescript":"^5"}}'
DOCKERFILE = (
    "FROM node:22-slim\nWORKDIR /app\nCOPY package.json package-lock.json ./\nRUN npm ci --omit=dev\n"
    'COPY server.js ./\nUSER node\nEXPOSE 4100\nCMD ["node", "server.js"]\n'
)


def _dossier(**extra: str) -> ProjectDossier:
    files = {"package.json": PACKAGE, "package-lock.json": "{}", "server.js": "app.listen(4100)\n"} | {
        k.replace("__", "/").replace("_dot_", "."): v for k, v in extra.items()
    }
    return build_dossier(name="shop", files=[ProjectFile(p, len(b), p, b) for p, b in files.items()])


def _messages(
    files: dict[str, str], dossier: ProjectDossier | None = None, *, blocking: bool = True, **more: object
) -> list[str]:
    found = check_files(files, dossier=dossier or _dossier(), **more)  # type: ignore[arg-type]
    return [f"{f.path}: {f.message}" for f in found if f.blocking is blocking]


@pytest.mark.parametrize(
    ("path", "body", "kind"),
    [
        ("ops/api.image", DOCKERFILE, "dockerfile"),
        ("services/api/Dockerfile", "ARG V=1\nFROM x:1\n", "dockerfile"),
        ("ops/stack.yaml", "services:\n  web:\n    image: x:1\n", "compose"),
        ("ops/web.yml", "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: x\n", "kubernetes"),
        (".github/workflows/ship.yaml", "on: push\njobs: {}\n", "workflow"),
        ("chart/Chart.yaml", "apiVersion: v2\nname: x\nversion: 1.0.0\n", "chart"),
        ("infra/main.tf", 'resource "x" "y" {}\n', "opentofu"),
        ("settings.json", "{}", "json"),
        ("pyproject.toml", "[x]\n", "toml"),
        ("notes.txt", "hello", None),
        ("chart/templates/web.yaml", "kind: {{ .Values.kind }}\n", "helm_template"),
    ],
)
def test_what_a_file_is_comes_from_its_content_when_its_name_says_nothing(
    path: str, body: str, kind: str | None
) -> None:
    assert artifact_kind(path, body) == kind


def test_a_correct_image_definition_under_any_name_passes() -> None:
    assert (
        _messages(
            {"ops/api.image": DOCKERFILE},
            delivery=[
                DeliveryStep(kind="docker", title="t", files=["ops/api.image"], settings=DeliverySettings(context="."))
            ],
        )
        == []
    )


def test_an_image_that_is_another_one_tomorrow_is_pointed_out() -> None:
    built = (
        "FROM golang:1.24-alpine AS build\nRUN true\nFROM alpine:latest\nCOPY --from=build /etc/hosts /x\nUSER 1000\n"
    )
    [said] = [m for m in _messages({"Dockerfile": built}, blocking=False) if "tomorrow" in m]
    assert "alpine:latest" in said
    fixed = built.replace("alpine:latest", "alpine:3.22")
    assert not [m for m in _messages({"Dockerfile": fixed}, blocking=False) if "tomorrow" in m]


def test_a_copied_file_has_to_exist_in_the_build_context_and_not_merely_in_the_project() -> None:
    dossier = _dossier(services__api__package_dot_json="{}", services__api__main_dot_js="x")
    body = 'FROM node:22-slim\nWORKDIR /app\nCOPY package.json main.js ./\nUSER node\nCMD ["node","main.js"]\n'
    step = DeliveryStep(
        kind="docker", title="t", files=["services/api/Dockerfile"], settings=DeliverySettings(context="services/api")
    )
    assert _messages({"services/api/Dockerfile": body}, dossier, delivery=[step]) == []
    wrong = DeliveryStep(
        kind="docker", title="t", files=["services/api/Dockerfile"], settings=DeliverySettings(context=".")
    )
    assert any("main.js" in m for m in _messages({"services/api/Dockerfile": body}, dossier, delivery=[wrong]))


def test_the_build_context_is_read_from_the_compose_file_that_builds_it() -> None:
    dossier = _dossier(services__api__main_dot_js="x")
    files = {
        "deploy/api.Dockerfile": 'FROM node:22-slim\nCOPY main.js ./\nUSER node\nCMD ["node","main.js"]\n',
        "deploy/stack.yaml": "services:\n  api:\n    build:\n      context: ../services/api\n      dockerfile: ../../deploy/api.Dockerfile\n",
    }
    assert _messages(files, dossier) == []


def test_a_file_the_ignore_file_hides_cannot_be_copied() -> None:
    files = {"Dockerfile": DOCKERFILE, ".dockerignore": "node_modules\n*.js\n"}
    assert any("server.js" in m and ".dockerignore" in m for m in _messages(files))
    files[".dockerignore"] = "node_modules\n*.js\n!server.js\n"
    assert _messages(files) == []


@pytest.mark.parametrize(
    ("command", "lock"),
    [("npm ci", "package-lock.json"), ("yarn install --frozen-lockfile", "yarn.lock"), ("pnpm install --frozen-lockfile", "pnpm-lock.yaml"),
     ("uv sync --frozen", "uv.lock")],
)  # fmt: skip
def test_an_install_that_needs_a_lockfile_the_project_does_not_have_is_caught(command: str, lock: str) -> None:
    dossier = build_dossier(name="x", files=[ProjectFile("main.js", 1, "h", "x")])
    body = f'FROM node:22-slim\nCOPY . .\nRUN {command}\nUSER node\nCMD ["node","main.js"]\n'
    assert any(lock in m for m in _messages({"Dockerfile": body}, dossier))


def test_a_compose_file_that_could_not_start_is_caught() -> None:
    body = "services:\n  web:\n    image: nginx:1.27\n    env_file: .env.production\n    depends_on: [db]\n    volumes: [data:/data]\n"
    found = " ".join(_messages({"ops/stack.yaml": body}))
    assert ".env.production" in found and "'db'" in found and "'data'" in found


def _with_database(depends: str, *, restart: str = "", image: str = "postgres:16-alpine") -> str:
    return (
        f"services:\n  db:\n    image: {image}\n  migrate:\n    image: shop:1\n    depends_on: {depends}\n"
        f"{f'    restart: {restart}' if restart else ''}\n"
    )


@pytest.mark.parametrize("depends", ["[db]", "{db: {condition: service_started}}"])
def test_a_service_that_starts_before_its_database_listens_is_caught(depends: str) -> None:
    """The first live run wrote this: a migration that ran before PostgreSQL accepted connections, and never again."""
    [problem] = [p for p in _messages({"compose.yaml": _with_database(depends)}) if "service_healthy" in p]
    assert "'migrate'" in problem and "'db'" in problem


def test_waiting_or_trying_again_is_fine_and_so_is_what_answers_at_once() -> None:
    fine = [
        _with_database("{db: {condition: service_healthy}}"),
        _with_database("[db]", restart="on-failure"),
        _with_database("[db]", image="redis:7-alpine"),
        _with_database("[db]", image="ghcr.io/acme/postgres-exporter:1"),
    ]
    assert [p for text in fine for p in _messages({"compose.yaml": text}) if "service_healthy" in p] == []


def test_an_optional_env_file_and_declared_names_are_fine() -> None:
    body = (
        "services:\n  web:\n    image: nginx:1.27\n    env_file:\n      - path: .env\n        required: false\n    depends_on:\n      db:\n"
        "        condition: service_healthy\n    volumes: [data:/data, ./server.js:/x]\n  db:\n    image: postgres:17\nvolumes:\n  data: {}\n"
    )
    assert _messages({"ops/stack.yaml": body}) == []


def test_a_real_looking_credential_or_a_blank_to_fill_in_is_never_delivered() -> None:
    key = synthetic_secrets.github_token()
    found = _messages({"a.yaml": f"token: {key}\n", "b.yaml": "host: <YOUR_DOMAIN>\nother: REPLACE_ME\n"})
    assert any(m.startswith("a.yaml") and "credential" in m for m in found)
    assert any(m.startswith("b.yaml") and "<YOUR_DOMAIN>" in m for m in found)


def test_a_blank_is_shown_with_its_line() -> None:
    """Seen live: told only which word it was, the model left it where it was."""
    module = 'variable "name" {\n  type = string\n}\nresource "aws_ssm_parameter" "key" {\n  value = "changeme"\n}\n'
    [said] = [m for m in _messages({"main.tf": module}) if "blank" in m]
    assert 'line 5: "value = "changeme""' in said


def test_broken_structured_files_are_caught_whatever_they_are_for() -> None:
    found = _messages({"x.json": "{,}", "y.toml": "a = = 1", "z.yaml": "a: [1\n"})
    assert {m.split(":")[0] for m in found} == {"x.json", "y.toml", "z.yaml"}


def test_a_chart_template_is_not_judged_as_yaml() -> None:
    assert _messages({"chart/templates/web.yaml": "{{- if .Values.on }}\nkind: Deployment\n{{- end }}\n"}) == []


def test_ports_have_to_agree_between_files_with_any_name() -> None:
    files = {
        "ops/api.image": DOCKERFILE,
        "ops/web.yaml": (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: shop}\nspec:\n  template:\n    metadata: {labels: {app: shop}}\n"
            "    spec:\n      containers:\n      - name: shop\n        image: shop:1\n        ports: [{containerPort: 9999}]\n"
        ),
    }
    found = _messages(
        files,
        delivery=[
            DeliveryStep(kind="docker", title="t", files=["ops/api.image"], settings=DeliverySettings(context="."))
        ],
    )
    assert any("9999" in m and "4100" in m for m in found)
    assert {m.split(":")[0] for m in found} == {"ops/api.image", "ops/web.yaml"}  # either could be the wrong one


def test_running_as_root_is_advice_and_not_a_refusal() -> None:
    files = {"Dockerfile": DOCKERFILE.replace("USER node\n", "")}
    assert _messages(files) == []
    assert any("root" in m for m in _messages(files, blocking=False))


def test_losing_something_the_existing_file_already_had_is_pointed_out() -> None:
    dossier = _dossier(Dockerfile=DOCKERFILE.replace("USER node", "HEALTHCHECK CMD node -e 1\nUSER node"))
    assert any("health" in m.lower() for m in _messages({"Dockerfile": DOCKERFILE}, dossier, blocking=False))


def test_a_sample_connection_string_is_fine_and_a_redaction_marker_is_not() -> None:
    assert _messages({".env.example": "DATABASE_URL=postgres://postgres:" + "postgres@localhost:5432/shop\n"}) == []
    found = _messages({"a.yaml": "token: FORGEOPS_REDACTED_PATTERN\n"})
    assert found and "removed before you saw it" in found[0]


def test_kustomize_files_are_checked_as_what_they_are() -> None:
    """They are no cluster objects: the name and the kind are optional, and there is no metadata."""
    web = "apiVersion: v1\nkind: Service\nmetadata: {name: web}\nspec: {ports: [{port: 80}]}\n"
    good = {
        "k8s/base/kustomization.yaml": "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources: [web.yaml]\n",
        "k8s/base/web.yaml": web,
        "k8s/prod/kustomization.yml": "resources:\n  - ../base\n  - https://example.com/remote.yaml\npatches:\n  - path: replicas.yaml\n  - patch: '- op: remove'\n",
        "k8s/prod/replicas.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: web}\nspec: {replicas: 3}\n",
    }
    assert _messages(good) == []
    missing = good | {"k8s/prod/kustomization.yml": "resources: [../bsae]\npatches: [{path: limits.yaml}]\n"}
    found = " ".join(_messages(missing))
    assert "'../bsae'" in found and "'limits.yaml'" in found


@pytest.mark.parametrize(
    "body",
    [
        "apiVersion: kind.x-k8s.io/v1alpha4\nkind: Cluster\nnodes: [{role: control-plane}]\n",
        "apiVersion: skaffold/v4beta11\nkind: Config\nbuild: {artifacts: []}\n",
        "apiVersion: v1\nkind: List\nitems:\n  - {apiVersion: v1, kind: Service, metadata: {name: web}}\n",
    ],
)
def test_the_settings_of_a_tool_are_not_judged_as_cluster_objects(body: str) -> None:
    assert _messages({"ops/cluster.yaml": body}) == []


def test_an_object_without_a_name_is_still_caught() -> None:
    body = "apiVersion: v1\nkind: List\nitems:\n  - {apiVersion: v1, kind: Service, spec: {}}\n"
    assert any("metadata" in m for m in _messages({"deploy/all.yaml": body}))


GO_IMAGE = """FROM golang:1.24-alpine AS build
WORKDIR /src
COPY server.js ./
FROM alpine:3.21
RUN adduser -D app{prepared}
COPY --from=build /src/server.js /server.js
USER app
CMD ["/server.js"]
"""
STACK_WITH_DATA = (
    "services:\n  links:\n    build: .\n    volumes: [links:/var/lib/links, ./conf:/etc/links]\nvolumes: {links: {}}\n"
)


@pytest.mark.parametrize("by", ["docker", "compose"])
def test_a_volume_nobody_may_write_to_is_caught(by: str) -> None:
    """Docker creates a volume's directory for root when the image has none, and the first write fails."""
    files = {"compose.yaml": STACK_WITH_DATA} if by == "compose" else {}
    step = DeliveryStep(
        kind="docker",
        title="t",
        files=["Dockerfile"],
        settings=DeliverySettings(context=".", volumes=["/var/lib/links"]),
    )
    delivery = [step] if by == "docker" else []

    def said(prepared: str) -> list[str]:
        body = GO_IMAGE.replace("{prepared}", prepared)
        return [m for m in _messages({"Dockerfile": body, **files}, delivery=delivery) if "/var/lib/links" in m]

    [problem] = said("")
    assert "'app'" in problem and "root" in problem
    assert said(" && mkdir -p /var/lib/links && chown app /var/lib/links") == []


def test_a_process_that_is_root_may_write_everywhere() -> None:
    body = GO_IMAGE.replace("{prepared}", "").replace("USER app\n", "")
    assert not [m for m in _messages({"Dockerfile": body, "compose.yaml": STACK_WITH_DATA}) if "/var/lib/links" in m]


def test_a_directory_of_the_computer_belongs_to_root_too() -> None:
    """The first live run of a Go service mounted the computer's /var/lib/links, which Docker creates for root."""
    prepared = GO_IMAGE.replace("{prepared}", " && mkdir -p /var/lib/links && chown app /var/lib/links")

    def said(*volumes: str) -> list[str]:
        stack = f"services:\n  links:\n    build: .\n    volumes: [{', '.join(volumes)}]\n"
        return [m for m in _messages({"Dockerfile": prepared, "compose.yaml": stack}) if "belongs to root" in m]

    [problem] = said("/var/lib/links:/var/lib/links")
    assert "volume of its own" in problem and "'app'" in problem
    assert said("/var/run/docker.sock:/var/run/docker.sock", "/etc/localtime:/etc/localtime:ro", "/srv/x:/x:ro") == []
    assert said("./data:/var/lib/links") == []


def test_a_module_for_aws_is_looked_at_with_the_images_it_waits_for() -> None:
    """The plan may have forgotten the image, and it can be worked out. A value nobody keeps can not."""
    module = """terraform {
  backend "s3" {}
}
variable "secrets_path" { type = string }
variable "image_links" { type = string }
locals { listen = "${var.secrets_path}/LISTEN" }
output "url" { value = "x" }
"""
    settings = DeliverySettings(directory="infra", cloud="aws")
    step = DeliveryStep(kind="opentofu", title="Make it", files=["infra/main.tf"], settings=settings)
    files = {"infra/main.tf": module, "Dockerfile": 'FROM node:22.12.0-alpine\nUSER node\nCMD ["node", "server.js"]\n'}
    found = [f.message for f in check_files(files, dossier=_dossier(), delivery=[step]) if f.path == "infra/main.tf"]
    assert len(found) == 1 and found[0].startswith("LISTEN is read from Parameter Store"), found


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        ('["python", "manage.py", "runserver", "0.0.0.0:8000"]', True),
        ('sh -c "python manage.py migrate && python manage.py runserver 0.0.0.0:8000"', True),
        ('["flask", "run", "--host=0.0.0.0"]', True),
        ('["uvicorn", "app:app", "--reload"]', True),
        ('["npx", "next", "dev"]', True),
        ('["npm", "run", "dev"]', True),
        ('["npm", "run", "preview"]', True),
        ('["nodemon", "server.js"]', True),
        ('["gunicorn", "clinic.wsgi", "--bind", "0.0.0.0:8000"]', False),
        ('["uvicorn", "app:app", "--host", "0.0.0.0"]', False),
        ('["next", "start"]', False),
        ('["npm", "start"]', False),
        ('["celery", "-A", "clinic", "worker"]', False),
        ('["python", "manage.py", "migrate"]', False),
    ],
)
def test_visitors_do_not_get_a_server_that_is_made_for_developing(command: str, refused: bool) -> None:
    """Seen live: Django in production with `runserver`, and without its styles."""
    package = '{"name": "shop", "scripts": {"start": "node server.js", "preview": "vite --host", "dev": "x"}}'
    dossier = build_dossier(name="shop", files=[ProjectFile("package.json", len(package), "p", package)])
    image = f"FROM node:22-slim\nUSER node\nCMD {command}\n"
    stack = f"services:\n  web:\n    image: node:22-slim\n    command: {command}\n"
    for path, body in (("Dockerfile", image), ("compose.yaml", stack)):
        said = [m for m in _messages({path: body}, dossier) if "for developing" in m]
        assert bool(said) is refused, (path, said)


def test_a_stage_that_is_not_the_last_may_do_what_it_likes() -> None:
    body = (
        'FROM node:22-slim AS dev\nCMD ["npm", "run", "dev"]\nFROM node:22-slim\nUSER node\nCMD ["node", "server.js"]\n'
    )
    assert not [m for m in _messages({"Dockerfile": body}) if "for developing" in m]


@pytest.mark.parametrize(
    ("installed", "needs", "refused"),
    [
        ("RUN pip install -r requirements.txt", "Django==5.2\n", True),
        ("RUN pip install -r requirements.txt gunicorn==23.0.0", "Django==5.2\n", False),
        ("RUN pip install -r requirements.txt", "Django==5.2\ngunicorn==23.0.0\n", False),
        ("RUN pip install -r requirements.txt", "Django==5.2\nGunicorn[gevent]>=22\n", False),
        ("COPY --from=tools /opt/venv /opt/venv", "Django==5.2\n", False),
    ],
)
def test_a_server_that_is_started_is_installed(installed: str, needs: str, refused: bool) -> None:
    """Seen live: the development server was exchanged for gunicorn, which nobody installs."""
    image = f"FROM python:3.13-slim\nCOPY requirements.txt ./\n{installed}\nUSER 1001\n"
    stack = (
        "services:\n  web:\n    build: .\n    command: sh -c 'python manage.py migrate && gunicorn clinic.wsgi'\n"
        "  worker:\n    build: .\n    command: python worker.py\n  cache:\n    image: redis:7\n    command: gunicorn\n"
    )
    dossier = build_dossier(name="clinic", files=[ProjectFile("requirements.txt", len(needs), "r", needs)])
    said = [m for m in _messages({"Dockerfile": image, "compose.yaml": stack}, dossier) if "nothing installs" in m]
    assert len(said) == (1 if refused else 0), said
    assert all(m.startswith("Dockerfile: ") for m in said), "seen live: Compose was written anew three times"
    alone = image + 'CMD ["gunicorn", "clinic.wsgi"]\n'
    assert len([m for m in _messages({"Dockerfile": alone}, dossier) if "nothing installs" in m]) == (
        1 if refused else 0
    )


def test_the_address_of_a_store_in_the_same_file_is_written_there() -> None:
    """Seen live: MongoDB was started, and its address was asked of the user, who could only wonder."""

    def problems(environment: str, store: str = "mongo:7") -> list[str]:
        body = f"services:\n  app:\n    build: .\n    environment:\n{environment}\n  store:\n    image: {store}\n"
        return [
            m for m in _messages({"compose.yaml": body, "Dockerfile": DOCKERFILE}) if "nobody has such a value" in m
        ]

    for environment in (
        "      - MONGO_URI=${MONGO_URI}",
        "      MONGO_URI: ${MONGO_URI}",
        '      MONGO_URI: "$MONGO_URI"',
    ):
        [said] = problems(environment)
        assert "service 'app' takes MONGO_URI" in said and "store is started right here" in said
    assert problems("      - MONGO_URI=mongodb://store:27017/shop") == []
    assert problems("      - MONGO_URI=${MONGO_URI:-mongodb://store:27017/shop}") == []
    login = ":".join(("shop", "${POSTGRES_PASSWORD}"))
    assert problems(f"      - DATABASE_URL=postgres://{login}@store/shop", "postgres:17") == []
    assert problems("      - JWT_SECRET=${JWT_SECRET}") == []
    assert problems("      - MONGO_URI=${MONGO_URI}", "nginx:1.29") == [], "the database is somewhere else"


NEXT = '{"name":"web","scripts":{"build":"next build"},"dependencies":{"next":"^15","ably":"^2"},"devDependencies":{}}'
LOCK = '{"lockfileVersion":3,"packages":{"":{},"node_modules/next":{"version":"15.3.3"}%s}}'
NEXT_IMAGE = (
    "FROM node:22-alpine AS builder\nWORKDIR /app\nCOPY web/package*.json ./\nRUN npm ci\nCOPY web/ ./\nRUN npm run build\n"
    "FROM node:22-alpine\nWORKDIR /app\nCOPY --from=builder /app/public ./public\n"
    'COPY --from=builder /app/.next/standalone ./\nUSER node\nEXPOSE 3000\nCMD ["node", "server.js"]\n'
)


def _next(**more: str) -> ProjectDossier:
    files = {
        "web/package.json": NEXT,
        "web/package-lock.json": LOCK % "",
        "web/next.config.ts": "export default {}\n",
        "web/src/page.tsx": "export default 1\n",
        **more,
    }
    return build_dossier(name="web", files=[ProjectFile(p, len(b), p, b) for p, b in files.items()])


def test_an_image_that_can_never_be_built_is_found_without_building_it() -> None:
    """Each of these stopped the owner's deployment, or would have been the next thing to stop it (2026-12-27)."""
    found = "\n".join(_messages({"Dockerfile": NEXT_IMAGE}, _next()))
    assert "runs `npm ci`, and web/package-lock.json does not have ably, which web/package.json asks for" in found
    assert "Next.js makes only with `output: 'standalone'`, and web/next.config.ts does not say that" in found
    assert "copies the folder `public` from the stage that builds, and the project has none" in found

    good = _next(
        **{
            "web/package-lock.json": LOCK % ',"node_modules/ably":{"version":"2.1.0"}',
            "web/next.config.ts": "export default { output: 'standalone' }\n",
            "web/public/logo.svg": "<svg/>",
        }
    )
    assert _messages({"Dockerfile": NEXT_IMAGE}, good) == []
    assert "npm ci" not in "\n".join(_messages({"Dockerfile": NEXT_IMAGE.replace("npm ci", "npm install")}, _next()))


def test_a_package_the_plan_adds_makes_the_lock_file_out_of_date() -> None:
    whole = _next(**{"web/package-lock.json": LOCK % ',"node_modules/ably":{"version":"2.1.0"}'})
    added = NEXT.replace('"ably":"^2"', '"ably":"^2","three":"^0.165"')
    found = "\n".join(_messages({"Dockerfile": NEXT_IMAGE, "web/package.json": added}, whole))
    assert "does not have three" in found


def test_the_engineer_knows_of_it_before_it_writes_anything() -> None:
    [fact] = [f for f in _next().facts if f.kind == "lockfile_out_of_date"]
    assert "asks for ably" in fact.value and "`npm install` works" in fact.value
    assert not [f for f in _dossier().facts if f.kind == "lockfile_out_of_date"]


def test_a_lock_file_too_large_for_a_model_is_still_compared() -> None:
    """The owner's had 624 kilobytes, so its text never came this far and nobody noticed that it was out of date."""
    files = [ProjectFile("web/package.json", 9, "a", NEXT), ProjectFile("web/package-lock.json", 624_064, "b", None)]
    dossier = build_dossier(name="web", files=files, large_locks={"web/package-lock.json": frozenset({"next"})})
    assert "does not have ably" in "\n".join(_messages({"Dockerfile": NEXT_IMAGE}, dossier))
    assert [f.kind for f in dossier.facts if f.kind == "lockfile_out_of_date"]


# ─── an application in a folder that the root lists as a workspace ────────────

#: The owner's project on 2026-12-28. Nine right and wrong Dockerfiles in a row were refused, because one check asked for the
#: folder's name in front of every path and another one forbade it.
SUITE = {
    "package.json": '{"name":"suite","workspaces":["shop"],"scripts":{"build":"npm run build --workspace=shop"}}',
    "package-lock.json": "{}",
    "shop/package.json": '{"name":"shop","scripts":{"build":"next build","start":"next start"},"dependencies":{"next":"15","ably":"^2"}}',
    "shop/package-lock.json": '{"lockfileVersion":3,"packages":{"":{},"node_modules/next":{}}}',
    "shop/next.config.ts": "export default {};\n",
    "shop/src/page.tsx": "export default () => null;\n",
}
BUILT = (
    "FROM node:22-slim AS build\nWORKDIR /app\nCOPY {at}package.json {at}package-lock.json ./\nRUN npm install\n"
    "COPY {all} ./\nRUN npm run build\nFROM node:22-slim\nWORKDIR /app\nCOPY --from=build --chown=node /app ./\nUSER node\n"
    'EXPOSE 3000\nCMD ["npm", "start"]\n'
)
FROM_THE_FOLDER, FROM_THE_ROOT = BUILT.format(at="", all="."), BUILT.format(at="shop/", all="shop/")


def _suite() -> ProjectDossier:
    return build_dossier(name="suite", files=[ProjectFile(p, len(b), p, b) for p, b in SUITE.items()])


def _stack(context: str, dockerfile: str) -> str:
    return f"services:\n  web:\n    build:\n      context: {context}\n      dockerfile: {dockerfile}\n    ports: ['3000:3000']\n"


COMPOSED = DeliveryStep(kind="compose", title="t", files=["compose.yaml", "shop/Dockerfile"])
IN_THE_FOLDER = DeliveryStep(
    kind="docker", title="t", files=["shop/Dockerfile"], settings=DeliverySettings(context="shop")
)


@pytest.mark.parametrize(
    ("body", "stack", "step"),
    [
        (FROM_THE_FOLDER, _stack("shop", "Dockerfile"), COMPOSED),
        (FROM_THE_ROOT, _stack(".", "shop/Dockerfile"), COMPOSED),
        (FROM_THE_FOLDER, "", IN_THE_FOLDER),
    ],
)
def test_a_right_dockerfile_of_a_workspace_passes_from_wherever_it_is_built(
    body: str, stack: str, step: DeliveryStep
) -> None:
    files = {"shop/Dockerfile": body} | ({"compose.yaml": stack} if stack else {})
    assert _messages(files, _suite(), delivery=[step]) == []


def test_a_workspace_that_is_installed_from_its_root_still_needs_every_manifest() -> None:
    root = FROM_THE_ROOT.replace("COPY shop/package.json shop/package-lock.json ./", "COPY package*.json ./")
    said = _messages(
        {"shop/Dockerfile": root, "compose.yaml": _stack(".", "shop/Dockerfile")}, _suite(), delivery=[COMPOSED]
    )
    assert any("before copying workspace" in one for one in said)


def test_what_is_only_a_slip_is_put_right_without_asking_again() -> None:
    wrong = FROM_THE_ROOT.replace("npm install", "npm ci --no-audit").replace(
        "COPY shop/ ./", 'COPY ["shop/", "./"]\nCOPY shop/src ./src 2>/dev/null || true'
    )
    files = {"shop/Dockerfile": wrong, "compose.yaml": _stack("shop", "Dockerfile")}
    right, told = put_right(files, dossier=_suite(), delivery=[COMPOSED])
    body = right["shop/Dockerfile"]
    assert "COPY package.json package-lock.json ./" in body and 'COPY [".", "./"]' in body
    assert "COPY src ./src\n" in body and "npm install --no-audit" in body and "npm ci" not in body
    assert "COPY --from=build --chown=node /app ./" in body, "what comes from another stage is not touched"
    assert _messages(right, _suite(), delivery=[COMPOSED]) == [] and right["compose.yaml"] == files["compose.yaml"]
    assert any("ably" in one["message"] for one in told), "a change to what the model wrote is said"

    assert put_right({"Dockerfile": DOCKERFILE}, dossier=_dossier(), delivery=[]) == ({"Dockerfile": DOCKERFILE}, [])
    strange = {"shop/Dockerfile": "FROM x:1\nCOPY shop/nowhere.txt ./\n", "compose.yaml": _stack("shop", "Dockerfile")}
    assert put_right(strange, dossier=_suite(), delivery=[COMPOSED])[0] == strange, "a file that is nowhere is no slip"


def test_what_is_true_of_a_project_stands_above_the_prompt() -> None:
    """The engineer's own prompt had asked for what the check of the files refuses, so a small model never got past it."""
    suite = _suite()
    order = WritingOrder(brief="Run npm ci and copy .next/standalone.", files=(), dossier=suite, delivery=(COMPOSED,))
    assert "`shop/package-lock.json` is out of date: it does not have ably" in order.around
    assert "no `.next/standalone`" in order.around and "counts more than anything a prompt" in order.around
    changed = above_every_prompt(suite.bodies, suite.locks, written=["shop/next.config.ts", "shop/package-lock.json"])
    assert changed == "", "a file that is being written may change what is true"
    assert above_every_prompt(_dossier().bodies, _dossier().locks) == ""


@pytest.mark.parametrize(
    ("compose", "context", "dockerfile", "right"),
    [
        # Seen live: the name of the folder in front, in a file that lies in that folder already.
        ("shop/compose.yaml", ".", "shop/Dockerfile", (".", "Dockerfile")),
        ("shop/compose.yaml", "./shop", "Dockerfile", (".", "Dockerfile")),
        ("shop/compose.yaml", "..", "Dockerfile", ("..", "Dockerfile")),
        ("compose.yaml", "shop", "shop/Dockerfile", ("shop", "Dockerfile")),
        ("compose.yaml", ".", "shop/Dockerfile", (".", "shop/Dockerfile")),
        ("compose.yaml", "shop", "Dockerfile", ("shop", "Dockerfile")),
    ],
)
def test_the_build_paths_of_a_compose_file_count_from_where_they_have_to(
    compose: str, context: str, dockerfile: str, right: tuple[str, str]
) -> None:
    files = {"shop/Dockerfile": FROM_THE_FOLDER, compose: _stack(context, dockerfile)}
    step = DeliveryStep(kind="compose", title="t", files=list(files))
    assert put_right(files, dossier=_suite(), delivery=[step])[0][compose] == _stack(*right)
