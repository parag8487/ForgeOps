# SPDX-License-Identifier: Apache-2.0
"""The checks a generated file has to pass, given the project it is for and how it will be used.

BLOCKING means the file would not work: it does not parse, it copies something that is not there, it needs a file
nobody has, two files disagree about a port. ADVICE means it would work and could be better. A user may decide against
advice, so advice never stops a file; it is given to the writer once and then shown to the user.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import tomllib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import yaml

from ..core.aws_module import files_of, module_problems
from ..core.content_regression import regression_findings
from ..core.needed_values import addresses_nobody_has, with_its_images
from ..core.node_facts import lock_beside, next_configs, not_in_the_lock
from ..core.plan_contract import DeliveryStep
from ..core.project_dossier import ProjectDossier
from ..secrets.redaction import redact_source
from .artifact_checks import (
    _package_scripts,
    artifact_kind,
    default_contexts,
    in_context,
    logical_dockerfile,
    validate_artifacts,
    yaml_trouble,
)

__all__ = ["Finding", "artifact_kind", "check_files"]


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    message: str
    blocking: bool = True


@dataclass(frozen=True, slots=True)
class _File:
    path: str
    content: str


#: A blank somebody would have to fill in: `<YOUR_DOMAIN>`, `<your-project-id>`, `REPLACE_ME`, `CHANGEME`.
_BLANK: Final = re.compile(
    r"<\s*(?:YOUR|your|INSERT|insert|REPLACE|replace|ENTER|enter)[\w .\-]*>|\b(?:REPLACE[_-]?ME|CHANGE[_-]?ME|CHANGEIT|FIXME)\b|\bTODO\b\s*[:(]",
    re.I,
)
_LOCKFILES: Final = (
    (re.compile(r"\bnpm\s+(?:clean-install|ci)\b"), ("package-lock.json", "npm-shrinkwrap.json"), "npm ci"),
    (re.compile(r"\byarn\s+(?:install\s+)?[^&|;]*--(?:frozen-lockfile|immutable)\b"), ("yarn.lock",), "yarn with a frozen lockfile"),
    (re.compile(r"\bpnpm\s+(?:install|i)\b[^&|;]*--frozen-lockfile\b"), ("pnpm-lock.yaml",), "pnpm with a frozen lockfile"),
    (re.compile(r"\bbun\s+(?:install|i)\b[^&|;]*--frozen-lockfile\b"), ("bun.lock", "bun.lockb"), "bun with a frozen lockfile"),
    (re.compile(r"\buv\s+sync\b[^&|;]*--(?:frozen|locked)\b"), ("uv.lock",), "uv sync with a frozen lockfile"),
    (re.compile(r"\bcargo\s+\w+\b[^&|;]*--locked\b"), ("cargo.lock",), "cargo --locked"),
)  # fmt: skip


def check_files(
    files: Mapping[str, str], *, dossier: ProjectDossier, delivery: Sequence[DeliveryStep] = ()
) -> list[Finding]:
    """Everything wrong with `files`, each finding attached to every file that could be the wrong one."""
    artifacts = [_File(path, content) for path, content in files.items()]
    kinds = {path: artifact_kind(path, content) for path, content in files.items()}
    existing = {
        **{path.lower(): "" for path in dossier.paths},
        **{path.lower(): body for path, body in dossier.bodies.items()},
    }
    contexts = _contexts(files, kinds, dossier, delivery)
    found: list[Finding] = []

    for message in validate_artifacts(artifacts, existing, contexts=contexts):
        found += _attached(message, files)
    for message in regression_findings(artifacts, {**existing, **dossier.bodies}):
        found += [Finding(f.path, f.message, blocking=False) for f in _attached(message, files)]

    scripts, _ = _package_scripts(existing)
    everything = {*dossier.paths, *files}
    kept = _kept_directories(files, kinds, delivery)
    for path, content in files.items():
        kind = kinds[path]
        found += [Finding(path, message) for message in _syntax(content, kind)]
        found += [Finding(path, message) for message in _blanks_and_credentials(content)]
        found += [Finding(path, message) for message in _for_developing(kind, content, scripts)]
        if kind == "dockerfile":
            body = logical_dockerfile(content)
            for message in _image_problems(
                path, body, contexts.get(path) or default_contexts(path), files, dossier, everything
            ):
                found.append(Finding(path, message))
            found += [Finding(path, message) for message in _unwritable(body, kept.get(path, ()))]
            found += [Finding(path, message) for message in _not_installed(_started_by(body), body, dossier)]
            found += [
                Finding(path, f"`{image}` is another image tomorrow. Name the version it is built on", False)
                for image in _moving_images(body)
            ]
        if kind == "compose":
            found += [Finding(path, message) for message in _compose_problems(path, content, everything)]
            for service in _services(content).values():
                _, image = _built_from(path, service.get("build"))
                body = files.get(image) or dossier.bodies.get(image) or ""
                if body:
                    started = " ".join(str(service.get(key) or "") for key in ("entrypoint", "command"))
                    # The image is where it is put right, so the finding goes there when the image is being written.
                    where = image if image in files else path
                    found += [Finding(where, m) for m in _not_installed(started, logical_dockerfile(body), dossier)]
                if body and (user := _user_of(logical_dockerfile(body))) != "root":
                    found += [Finding(path, message) for message in _roots_directories(service, user)]
        if kind == "kustomization":
            found += [Finding(path, message) for message in _kustomization_problems(path, content, everything)]
    everywhere = {**dossier.bodies, **files}
    for step in delivery:
        # A finding about a file nobody writes now, or about the module as a whole, goes to one that is being written.
        for path, message, blocking in module_problems(
            with_its_images(step, everywhere), everywhere, before=dossier.bodies
        ):
            written = [path] if path in files else [p for p in files if p in files_of(step, files)][:1]
            found += [Finding(p, message, blocking) for p in written]

    unique: dict[tuple[str, str], Finding] = {}
    for finding in found:
        unique.setdefault((finding.path, finding.message), finding)
    return list(unique.values())


_AFTER_A_COPY: Final = re.compile(r"\s+(?:\d?>|\|\||&&).*$")


def put_right(
    files: Mapping[str, str], *, dossier: ProjectDossier, delivery: Sequence[DeliveryStep] = ()
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The same files without the slips that have only one right answer, and what was changed.

    A path with the build folder's name in front, shell words behind a COPY, and `npm ci` with a lock file that is out of
    date. Each of them once cost an attempt and a request, and a smaller model did not get them right in three.
    """
    right = dict(files)
    told: list[dict[str, str]] = []
    kinds = {path: artifact_kind(path, content) for path, content in files.items()}
    everything = {*dossier.paths, *files}
    for path in [p for p, kind in kinds.items() if kind == "compose"]:
        right[path] = _from_the_compose_file(path, right[path], everything)
        if right[path] != files[path]:
            told.append({"path": path, "message": "Its build paths are now written from the folder this file is in."})
    contexts = _contexts(right, kinds, dossier, delivery)
    for path in [p for p, kind in kinds.items() if kind == "dockerfile"]:
        built_from = {posixpath.normpath(one.replace("\\", "/")).strip("/") for one in contexts.get(path, ())}
        if len(built_from) != 1:
            continue  # nobody knows which folder is meant, or there are several
        base = built_from.pop()
        there = [one.lower() for one in in_context(everything, "" if base == "." else base)]
        lines: list[str] = []
        whole = True
        for line in right[path].split("\n"):
            single = whole and not line.rstrip().endswith("\\")
            whole = not line.rstrip().endswith("\\")
            lines.append(_from_the_folder(line, base, there) if single else line)
        body = "\n".join(lines)
        if body != right[path]:
            told.append(
                {"path": path, "message": f"Its paths are now written from '{base}', the folder it is built from."}
            )
        for reason in _lock_out_of_date(logical_dockerfile(body), base, {**dossier.bodies, **files}, dossier.locks)[:1]:
            body = re.sub(r"\bnpm\s+(?:ci|clean-install)\b", "npm install", body)
            told.append({"path": path, "message": f"It installs with `npm install`: {reason.split(', so that')[0]}."})
        right[path] = body
    return right, told


def _from_the_compose_file(path: str, content: str, everything: Collection[str]) -> str:
    """A Compose file whose build paths were written from the project, although they count from the file and from the context."""
    home = path.rpartition("/")[0]
    folders = {"."} | {one.rpartition("/")[0] or "." for one in everything}
    folders |= {"/".join(f.split("/")[:n]) for f in list(folders) for n in range(1, f.count("/") + 1)}
    changes: dict[tuple[str, str], set[str]] = {}
    for service in _services(content).values():
        build = service.get("build")
        said = {"context": build} if isinstance(build, str) else dict(build or {}) if isinstance(build, Mapping) else {}
        if not said:
            continue
        written, file = str(said.get("context") or "."), str(said.get("dockerfile") or "Dockerfile")
        context = posixpath.normpath(posixpath.join(home, written))
        if context not in folders and posixpath.normpath(written) in folders:
            context = posixpath.normpath(written)
            changes.setdefault(("context", written), set()).add(posixpath.relpath(context, home or "."))
        meant = posixpath.normpath(file)
        if posixpath.normpath(posixpath.join(context, file)) not in everything and meant in everything:
            changes.setdefault(("dockerfile", file), set()).add(posixpath.relpath(meant, context))
        elif "dockerfile" in said:
            changes.setdefault(("dockerfile", file), set()).add(file)
    for (key, before), after in changes.items():
        if len(after) == 1 and (new := next(iter(after))) != before:  # the same words may be right in another service
            quoted = re.escape(before)
            names = r"context|build" if key == "context" else key
            content = re.sub(rf"(?m)^(\s*(?:{names}):\s*)([\"']?){quoted}\2(\s*(?:#.*)?)$", rf"\g<1>{new}\3", content)
    return content


def _from_the_folder(line: str, base: str, there: Sequence[str]) -> str:
    """One COPY line with its sources written from the build folder, as far as that is what makes them exist."""
    if not re.match(r"(?i)^\s*(?:COPY|ADD)\s", line) or "--from=" in line or "<<" in line:
        return line
    line = _AFTER_A_COPY.sub("", line)

    def exists(source: str) -> bool:
        clean = source.removeprefix("./").rstrip("/").lower()
        return (
            clean in ("", ".")
            or any(one == clean or one.startswith(f"{clean}/") for one in there)
            or (any(c in clean for c in "*?[") and any(fnmatch.fnmatch(one, clean) for one in there))
        )

    def shorter(match: re.Match[str]) -> str:
        source = match.group(0)
        inside = source.removeprefix("./")
        if exists(source) or not (inside + "/").lower().startswith(f"{base.lower()}/"):
            return source
        rest = inside[len(base) + 1 :] or "."
        return rest if exists(rest) else source

    if base == ".":
        return line
    head, _, rest = line.partition("[") if "[" in line and line.rstrip().endswith("]") else (line, "", "")
    if rest:
        names = re.findall(r'"((?:[^"\\]|\\.)*)"', rest)
        fixed = [re.sub(r"^.*$", shorter, one) for one in names[:-1]] + names[-1:]
        return f"{head}[{', '.join(json.dumps(one) for one in fixed)}]"
    words = re.split(r"(\s+)", line.rstrip())
    at = [i for i, word in enumerate(words) if word.strip() and not word.startswith("--")][1:-1]
    return "".join(re.sub(r"^.*$", shorter, word) if i in at else word for i, word in enumerate(words))


def _attached(message: str, files: Mapping[str, str]) -> list[Finding]:
    """Give a `path: message` line its file, and a cross-file line every file it names."""
    # Running as root works, and an operator may have a reason for it.
    blocking = "does not drop root" not in message
    path, separator, rest = message.partition(": ")
    if separator and path in files:
        return [Finding(path, rest, blocking)]
    named = [p for p in files if re.search(rf"(?<![\w./-]){re.escape(p)}(?![\w/-])", message)]
    text = message.removeprefix("cross-artifact: ")
    return [Finding(p, text, blocking) for p in named or list(files)]


def _contexts(
    files: Mapping[str, str], kinds: Mapping[str, str | None], dossier: ProjectDossier, delivery: Sequence[DeliveryStep]
) -> dict[str, list[str]]:
    """The build context of each Dockerfile, from whatever builds it: a delivery step, or a Compose file."""
    found: dict[str, list[str]] = {}
    images = [p for p, kind in kinds.items() if kind == "dockerfile"]
    for step in delivery:
        if step.kind == "docker":
            for path in step.files:
                if path in images:
                    found.setdefault(path, []).append(step.settings.context or ".")
        for image in step.settings.images:
            if image.dockerfile in images:
                found.setdefault(image.dockerfile, []).append(image.context or ".")
    composes = {p: c for p, c in files.items() if kinds[p] == "compose"}
    composes |= {
        p: b
        for p, b in dossier.bodies.items()
        if p not in files and p in dossier.deployment_files and artifact_kind(p, b) == "compose"
    }
    for path, content in composes.items():
        for service in _services(content).values():
            directory, image = _built_from(path, service.get("build"))
            if image in images:
                found.setdefault(image, []).append(directory)
    return found


def _built_from(compose: str, build: Any) -> tuple[str, str]:
    """The build context and the Dockerfile of a Compose service, relative to the project. Empty when it builds nothing."""
    if build is None:
        return "", ""
    said = {"context": build} if isinstance(build, str) else dict(build or {})
    directory = posixpath.normpath(posixpath.join(compose.rpartition("/")[0], str(said.get("context") or ".")))
    image = posixpath.normpath(posixpath.join(directory, str(said.get("dockerfile") or "Dockerfile")))
    return directory, image.removeprefix("./")


def _kept_directories(
    files: Mapping[str, str], kinds: Mapping[str, str | None], delivery: Sequence[DeliveryStep]
) -> dict[str, set[str]]:
    """For each Dockerfile, the directories in its container that a volume is mounted on."""
    kept: dict[str, set[str]] = {}
    for step in delivery:
        if step.kind == "docker":
            for path in step.files:
                kept.setdefault(path, set()).update(step.settings.volumes)
    for path, content in files.items():
        for service in _services(content).values() if kinds[path] == "compose" else ():
            _, image = _built_from(path, service.get("build"))
            for volume in service.get("volumes") or () if image else ():
                if isinstance(volume, Mapping):
                    source, target = str(volume.get("source") or ""), str(volume.get("target") or "")
                else:
                    source, target = (*str(volume).split(":"), "")[:2]
                # A directory of the project belongs to whoever it belongs to there. Docker creates only its own volumes.
                if target.startswith("/") and re.fullmatch(r"[A-Za-z0-9][\w.-]*", source):
                    kept.setdefault(image, set()).add(target)
    return kept


def _user_of(body: str) -> str:
    """Who the process of an image is, as far as its last stage says."""
    last = re.split(r"(?im)^(?=FROM\s)", body)[-1]
    users = re.findall(r"(?im)^USER\s+[\"']?([^\s\"':]+)", last)
    user = users[-1] if users else "nonroot" if re.match(r"(?i)FROM\s+\S*nonroot", last) else "root"
    return "root" if user == "0" else user


#: Parts of a computer that are there already, and are looked at rather than written to.
_SYSTEM_PATHS: Final = re.compile(r"^/(?:var/run|run|etc|proc|sys|dev)(?:/|$)")


def _roots_directories(service: Mapping[str, Any], user: str) -> list[str]:
    """Directories of the computer, outside the project, that a service writes to. Docker creates a missing one for root."""
    found = []
    for volume in service.get("volumes") or ():
        if isinstance(volume, Mapping):
            source, target = str(volume.get("source") or ""), str(volume.get("target") or "")
            readonly = bool(volume.get("read_only"))
        else:
            source, target, options = (*str(volume).split(":"), "", "")[:3]
            readonly = "ro" in options.split(",")
        if source.startswith("/") and not readonly and not _SYSTEM_PATHS.match(source):
            found.append(
                f"it mounts '{source}' of the computer on '{target}'. Docker creates that directory if it is missing, it then "
                f"belongs to root, and the process, which is '{user}', cannot write there. Use a volume of its own (a name "
                "declared under `volumes`), which starts with what the image has in that directory"
            )
    return found


def _moving_images(body: str) -> list[str]:
    """The base images without a version. One that a build argument names is somebody else's decision."""
    stages = {"scratch"}
    moving: list[str] = []
    for found in re.finditer(r"^\s*FROM\s+(?:--\S+\s+)*(?P<image>\S+)(?:\s+AS\s+(?P<stage>\S+))?", body, re.I | re.M):
        image, tag = found["image"], found["image"].rsplit("/", 1)[-1].partition(":")[2]
        if image.lower() not in stages and "$" not in image and "@" not in image and tag in ("", "latest"):
            moving.append(image)
        if found["stage"]:
            stages.add(found["stage"].lower())
    return moving


def _unwritable(body: str, kept: Iterable[str]) -> list[str]:
    """A directory that Docker has to create for a volume is root's, and nobody else can write into it."""
    last = re.split(r"(?im)^(?=FROM\s)", body)[-1]
    user = _user_of(body)
    if user == "root":
        return []
    prepared = "\n".join(line for line in last.splitlines() if re.match(r"(?i)\s*(?:RUN|COPY|ADD)\s", line))
    return [
        f"the process runs as '{user}' and '{directory}' is kept in a volume, but the image does not prepare that directory. "
        f"Docker then creates it for root and the first write fails. Create it in the last stage and give it to '{user}' before "
        "USER; an image without a shell can copy an empty directory with --chown"
        for directory in sorted(kept)
        if not re.search(rf"(?<![\w-]){re.escape(directory.rstrip('/').rpartition('/')[2])}(?![\w-])", prepared)
    ]


def _services(content: str) -> dict[str, dict[str, Any]]:
    try:
        document = yaml.safe_load(content)
    except yaml.YAMLError:
        return {}
    services = document.get("services") if isinstance(document, Mapping) else None
    return (
        {str(n): dict(s) for n, s in services.items() if isinstance(s, Mapping)}
        if isinstance(services, Mapping)
        else {}
    )


def _syntax(content: str, kind: str | None) -> list[str]:
    """Whether the file can be read at all by whatever reads its format. Kinds with their own checker are read there."""
    try:
        if kind == "json":
            json.loads(re.sub(r"^\s*//[^\n]*$", "", content, flags=re.M))
        elif kind == "toml":
            tomllib.loads(content)
        elif kind == "yaml":
            list(yaml.safe_load_all(content))
    except ValueError as error:
        return [f"it is not valid {kind.upper() if kind else 'syntax'}: {error}"]
    except yaml.YAMLError as error:
        return [f"it is not valid YAML: {' '.join(str(error).split())[:300]}"]
    return []


def _blanks_and_credentials(content: str) -> list[str]:
    problems = []
    if redact_source(content)[1]:
        problems.append(
            "it contains what looks like a real credential; read it from the environment or a secret store instead"
        )
    if "FORGEOPS_REDACTED" in content:
        problems.append(
            "it contains FORGEOPS_REDACTED, which stands for a secret that was removed before you saw it; read the value from a named variable instead"
        )
    if blanks := [
        f'line {n}: "{line.strip()[:160]}"' for n, line in enumerate(content.splitlines(), 1) if _BLANK.search(line)
    ]:
        problems.append(
            f"it leaves a blank for somebody to fill in, or speaks of one ({'; '.join(blanks[:5])}); use a value from the project, "
            "or read it from a named variable, and keep such words out of comments as well"
        )
    return problems


# ─── images ───────────────────────────────────────────────────────────────────


def _image_problems(
    path: str,
    body: str,
    contexts: Iterable[str],
    files: Mapping[str, str],
    dossier: ProjectDossier,
    everything: Iterable[str],
) -> list[str]:
    """What would stop this build in EVERY directory it may be built from."""
    per_context = [_problems_in(path, body, context, files, dossier, everything) for context in contexts]
    return min(per_context, key=len) if per_context else []


#: Servers that frameworks bring for the person who writes the code, by what starts them.
_DEVELOPMENT_SERVERS: Final = re.compile(
    r"\bmanage\.py runserver\b|\bflask\b.* run\b|\bfastapi dev\b|\b(?:uvicorn|gunicorn|hypercorn)\b.* --reload\b|"
    r"\b(?:next|nuxt|astro|remix|gatsby) dev(?:elop)?\b|\bvite\b(?! (?:build|preview))|\bng serve\b|\bwebpack(?:-dev-server| serve)\b|"
    r"\b(?:nodemon|ts-node-dev|tsx watch|react-scripts start)\b|\bartisan serve\b|\b(?:npm|pnpm|yarn|bun)(?: run)? dev\b"
)
_NODE_SCRIPT: Final = re.compile(r"\b(?:npm|pnpm|yarn|bun)(?: run)? ([\w:.-]+)")


#: Programs that serve or run a Python project and come from a package of the same name.
_PYTHON_PROGRAMS: Final = ("gunicorn", "uvicorn", "hypercorn", "daphne", "waitress", "celery", "granian", "uwsgi")
_PYTHON_NEEDS: Final = re.compile(
    r"(?:^|/)(?:requirements[^/]*\.(?:txt|in)|pyproject\.toml|Pipfile|setup\.(?:py|cfg))$"
)


def _started_by(body: str) -> str:
    """The start command of an image's last stage."""
    last = re.split(r"(?im)^\s*FROM\s", body)[-1]
    return " ".join(re.findall(r"(?im)^\s*(?:CMD|ENTRYPOINT)\s+(.+)$", last))


def _not_installed(started: str, body: str, dossier: ProjectDossier) -> list[str]:
    """A program that is started in an image and gets there by no line of it. Only where the image says how it installs."""
    needs = "\n".join(text for path, text in dossier.bodies.items() if _PYTHON_NEEDS.search(path))
    installs = "\n".join(re.findall(r"(?im)^\s*RUN\b.*\b(?:pip3?|uv|poetry|pipenv)\b.*$", body))
    if not installs or not needs:
        return []
    return [
        f"it starts `{program}`, and nothing installs it: neither the project's requirements nor the image. Install it in the "
        "image, at a version that exists, beside the project's own requirements"
        for program in _PYTHON_PROGRAMS
        if re.search(rf"(?<![\w.-]){program}(?:-serve)?(?![\w.=-])", started)
        and not re.search(rf"(?i)(?<![\w.-]){program}(?![\w-])", f"{needs}\n{installs}")
    ]


def _for_developing(kind: str | None, content: str, scripts: Mapping[str, str]) -> list[str]:
    """A start command that is right on a developer's screen and wrong for visitors."""
    if kind == "dockerfile":
        last = re.split(r"(?im)^\s*FROM\s", logical_dockerfile(content))[-1]
        commands = re.findall(r"(?im)^\s*(?:CMD|ENTRYPOINT)\s+(.+)$", last)
    elif kind == "compose":
        commands = [str(s.get(key) or "") for s in _services(content).values() for key in ("entrypoint", "command")]
    elif kind == "kubernetes":
        commands = re.findall(r"(?m)^\s*(?:-\s+)?(?:command|args):\s*(\[.+\])\s*$", content)
    else:
        return []
    found = []
    for command in commands:
        plain = " ".join(re.sub(r"[\[\]\"',]", " ", command).split())
        started = " ".join([plain, *(scripts.get(name, "") for name in _NODE_SCRIPT.findall(plain))])
        if server := _DEVELOPMENT_SERVERS.search(started):
            found.append(
                f"it starts `{server.group()}`, which is a server for developing: it is slow, falls over under load, may show "
                "the code to visitors, and with debugging off it can leave out the styles and pictures. Start the server the "
                "application is run with in production, install it here if the project does not have it, build what has to be "
                "built, and make sure that the static files are served"
            )
    return found


def _problems_in(
    path: str, body: str, context: str, files: Mapping[str, str], dossier: ProjectDossier, everything: Iterable[str]
) -> list[str]:
    available = in_context(everything, context)
    names = {p.rsplit("/", 1)[-1].lower() for p in available}
    problems = []
    runs = "\n".join(line for line in body.splitlines() if re.match(r"(?i)^\s*RUN\s", line))
    for pattern, lockfiles, what in _LOCKFILES:
        if pattern.search(runs) and not names & set(lockfiles):
            problems.append(f"it runs {what}, which needs {' or '.join(lockfiles)}, and the build context has none")
    bodies = {**dossier.bodies, **files}
    problems += _lock_out_of_date(body, context, bodies, dossier.locks)
    problems += _never_made(body, context, bodies, available)

    ignore_name, ignore = _ignore_file(path, context, files, dossier)
    if ignore:
        rules = _ignore_rules(ignore)
        for source in _copied(body):
            matching = [p for p in available if _is_source(p, source)]
            if matching and all(_ignored(p, rules) for p in matching):
                problems.append(f"it copies '{source}', which {ignore_name} keeps out of the build context")
    return problems


def _lock_out_of_date(
    body: str, context: str, bodies: Mapping[str, str], locks: Mapping[str, frozenset[str]]
) -> list[str]:
    """`npm ci` with a lock file that does not have what package.json asks for. It stops every time, after half a minute."""
    found: list[str] = []
    copied: list[str] = []
    for line in body.splitlines():
        if re.match(r"(?i)^\s*FROM\s", line):
            copied = []
        elif re.match(r"(?i)^\s*(?:COPY|ADD)\s", line):
            copied += [s.rpartition("/")[0] for s in _copied(line) if re.search(r"(?:^|/)package[^/]*\.json$", s)]
            if not copied and re.match(r"(?i)^\s*COPY\s+\.\s", line):
                copied = [""]
        elif re.search(r"(?i)^\s*RUN\s.*\bnpm\s+(?:clean-install|ci)\b", line) and "npm install" not in line:
            for folder in dict.fromkeys(copied):
                path = posixpath.normpath(posixpath.join(context, folder, "package.json"))
                package, lock = bodies.get(path), locks.get(lock_beside(path))
                if package and lock and (absent := not_in_the_lock(package, lock)):
                    found.append(
                        f"it runs `npm ci`, and {lock_beside(path)} does not have {', '.join(absent[:6])}"
                        f"{' and others' if len(absent) > 6 else ''}, which {path} asks for, so that stops the build. Use "
                        "`npm install` in the image until the lock file is made again"
                    )
    return found


def _never_made(body: str, context: str, bodies: Mapping[str, str], available: Sequence[str]) -> list[str]:
    """Folders of a finished Next.js build that this project does not make."""
    configs = {p: made for p, made in next_configs(bodies).items() if in_context([p], context)}
    from_a_stage = "\n".join(line for line in body.splitlines() if re.match(r"(?i)^\s*COPY\s.*--from=", line))
    found = []
    if ".next/standalone" in from_a_stage and configs and not any(configs.values()):
        found.append(
            f"it copies `.next/standalone`, which Next.js makes only with `output: 'standalone'`, and {' and '.join(sorted(configs))} "
            f"{'do' if len(configs) > 1 else 'does'} not say that. Add it there, as a change to the application, or copy `.next`, `node_modules` and `package.json` "
            "and start it with `next start`"
        )
    if configs and re.search(r"/public/?\s", from_a_stage) and not any("public/" in path for path in available):
        found.append(
            "it copies the folder `public` from the stage that builds, and the project has none, so the build stops there"
        )
    return found


def _ignore_file(path: str, context: str, files: Mapping[str, str], dossier: ProjectDossier) -> tuple[str, str]:
    """The ignore file Docker uses: `<dockerfile>.dockerignore` when there is one, otherwise the context's own."""
    root = posixpath.normpath(posixpath.join(context, ".dockerignore"))
    for candidate in (f"{path}.dockerignore", root):
        body = files.get(candidate) or dossier.bodies.get(candidate)
        if body:
            return candidate, body
    return "", ""


def _copied(body: str) -> list[str]:
    sources: list[str] = []
    for line in body.splitlines():
        copy = re.match(r"(?i)^\s*(?:COPY|ADD)\s+(.*)$", line)
        if not copy or "--from=" in copy.group(1):
            continue
        rest = " ".join(t for t in copy.group(1).split() if not t.startswith("--"))
        try:
            operands = [str(x) for x in json.loads(rest)] if rest.startswith("[") else rest.split()
        except ValueError:
            continue
        for source in operands[:-1]:
            clean = source.removeprefix("./").strip("/")
            if clean and clean != "." and "://" not in clean and "$" not in clean and not clean.startswith("<<"):
                sources.append(clean)
    return sources


def _glob(pattern: str) -> re.Pattern[str]:
    """Docker's ignore patterns: `**` crosses directories, `*` and `?` do not."""
    out, index = "", 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out, index = out + "(?:.*/)?", index + 3
        elif pattern.startswith("**", index):
            out, index = out + ".*", index + 2
        elif pattern[index] == "*":
            out, index = out + "[^/]*", index + 1
        elif pattern[index] == "?":
            out, index = out + "[^/]", index + 1
        else:
            out, index = out + re.escape(pattern[index]), index + 1
    return re.compile(out)


def _is_source(path: str, source: str) -> bool:
    if any(c in source for c in "*?["):
        return bool(_glob(source.lower()).fullmatch(path.lower()))
    return path.lower() == source.lower() or path.lower().startswith(source.lower() + "/")


def _ignore_rules(text: str) -> list[tuple[bool, re.Pattern[str]]]:
    rules = []
    for line in text.splitlines():
        pattern = line.strip()
        if not pattern or pattern.startswith("#"):
            continue
        keep = pattern.startswith("!")
        rules.append((keep, _glob(pattern.lstrip("!").strip().removeprefix("./").strip("/"))))
    return rules


def _ignored(path: str, rules: Sequence[tuple[bool, re.Pattern[str]]]) -> bool:
    """The last rule that matches the path or one of its directories decides, as in Docker."""
    parts = path.split("/")
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    ignored = False
    for keep, pattern in rules:
        if any(pattern.fullmatch(candidate) for candidate in candidates):
            ignored = not keep
    return ignored


# ─── compose ──────────────────────────────────────────────────────────────────


#: Databases and brokers that take seconds from the start of their container until they accept a connection.
_SLOW_TO_ACCEPT = re.compile(
    r"(?:^|/)(?:postgres|postgis|pgvector|timescaledb(?:-ha)?|mysql|mariadb|mongo|cassandra|cockroach|elasticsearch|"
    r"opensearch|rabbitmq|cp-kafka|kafka|mssql/server|neo4j)(?::|@|$)"
)


def _starts_too_early(services: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """A service that connects before its database listens fails once, and nothing starts it a second time."""
    problems = []
    for name, service in services.items():
        depends = service.get("depends_on") or ()
        policy = str(service.get("restart") or "no")
        for other in depends:
            how = depends[other] if isinstance(depends, Mapping) else None
            waits = isinstance(how, Mapping) and how.get("condition") == "service_healthy"
            image = str(services.get(str(other), {}).get("image") or "")
            if waits or policy not in ("no", "False") or not _SLOW_TO_ACCEPT.search(image):
                continue
            problems.append(
                f"service '{name}' starts as soon as the container of '{other}' has started, which is seconds before it "
                f"accepts connections, and nothing starts '{name}' again when it fails: give '{other}' a health check and "
                "wait for the condition `service_healthy`"
            )
    return problems


def _kustomization_problems(path: str, content: str, everything: Iterable[str]) -> list[str]:
    """What `kubectl apply -k` cannot find."""
    try:
        document = yaml.safe_load(content) or {}
    except yaml.YAMLError as exc:
        return [f"it is not parsable YAML: {yaml_trouble(exc, content)}"]
    if not isinstance(document, Mapping):
        return ["it is not a mapping"]
    base = path.rpartition("/")[0]
    known = {p.lower() for p in everything}
    wanted = [
        entry
        for key in ("resources", "bases", "components", "patchesStrategicMerge")
        for entry in document.get(key) or ()
    ]
    wanted += [patch.get("path") for patch in document.get("patches") or () if isinstance(patch, Mapping)]
    problems = []
    for entry in wanted:
        # An inline patch spans lines, and an address or a repository is fetched.
        if not isinstance(entry, str) or "\n" in entry or "://" in entry or re.match(r"[\w-]+\.[a-z]{2,}/", entry):
            continue
        target = posixpath.normpath(posixpath.join(base, entry)).lower()
        if target not in known and not any(p.startswith(f"{target}/") for p in known):
            problems.append(f"it refers to '{entry}', which is neither in the project nor among these files")
    return problems


def _compose_problems(path: str, content: str, everything: Iterable[str]) -> list[str]:
    """What `docker compose up` refuses before it starts anything, and what fails right after."""
    services = _services(content)
    try:
        document = yaml.safe_load(content) or {}
    except yaml.YAMLError:
        return []
    volumes = set((document.get("volumes") or {}) if isinstance(document.get("volumes"), Mapping) else ())
    base = path.rpartition("/")[0]
    known = {p.lower() for p in everything}
    problems = _starts_too_early(services)
    problems += [
        f"service '{service}' takes {name} from outside, and nobody has such a value: {' and '.join(stores)} is started right "
        f"here. Write the address here, with the name of that service as its host. A password in it may come from outside, "
        "under a name of its own"
        for service, name, stores in addresses_nobody_has(services)
    ]
    for name, service in services.items():
        env_file = service.get("env_file")
        for entry in env_file if isinstance(env_file, list) else [env_file] if env_file else []:
            required = not (isinstance(entry, Mapping) and entry.get("required") is False)
            wanted = str(entry.get("path") if isinstance(entry, Mapping) else entry)
            target = posixpath.normpath(posixpath.join(base, wanted)).lower()
            if required and "$" not in wanted and target not in known:
                problems.append(
                    f"service '{name}' requires the env_file '{wanted}', which is not in the project, so nothing starts; mark it "
                    "`required: false` or set the variables under `environment`"
                )
        depends = service.get("depends_on") or ()
        problems += [
            f"service '{name}' depends on '{d}', which is not a service in this file"
            for d in depends
            if str(d) not in services
        ]
        for volume in service.get("volumes") or ():
            source = str(volume.get("source") or "") if isinstance(volume, Mapping) else str(volume).split(":", 1)[0]
            named = (
                isinstance(volume, Mapping)
                and volume.get("type") == "volume"
                or (isinstance(volume, str) and ":" in volume)
            )
            if named and re.fullmatch(r"[A-Za-z0-9][\w.-]*", source) and source not in volumes:
                problems.append(
                    f"service '{name}' uses the volume '{source}', which the file does not declare under `volumes`"
                )
    return problems
