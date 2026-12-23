# SPDX-License-Identifier: Apache-2.0
"""Reconcile what the code imports against what the manifests declare.

WHY THIS IS DERIVED AND NOT ASKED FOR

After a scan the product knows what the project actually imports: `file_dependencies` holds one row per
import with `resolved` saying whether it pointed at another file in the repository or at something
outside it. The unresolved ones, minus each language's standard library, ARE the third-party
dependencies. Nothing has to be guessed and nothing has to be asked.

That makes two real defects checkable for the first time:

  * an UNDECLARED import — the code imports a package no manifest names, so the build works on the
    machine where it was installed by hand and fails everywhere else. This is the stronger finding of
    the two, because it is a build that is already broken and does not know it.
  * an UNUSED declaration — a manifest names a package nothing imports. That is install time, image
    size and attack surface bought for nothing, and it is usually the residue of a removed feature.

WHAT IT TAKES TO SAY THAT SOMETHING IS MISSING

A package is often imported under another name than it is installed with, is part of a module, comes with another package,
is declared in the manifest next door, or is no package at all but a shortcut to the project's own code. All of these are
looked at before a name is reported, because "your build is broken" about a build that works is worse than silence.

WHERE THIS REFUSES TO ANSWER

A version is either KNOWN EXACTLY, CONSTRAINED, or UNKNOWN, and the three are kept apart:

  * exact, from a lockfile — safe to pin
  * constrained, from a manifest ("^4.18.2") — carried through verbatim, never resolved, because
    resolving means running the package manager against the operator's tree
  * unknown — reported as unknown. A FABRICATED VERSION IS THE WORST OUTCOME AVAILABLE: it installs, it
    differs from what the developer tested, and nothing reports the substitution. The same rule this
    codebase applies to an absent embedding and to `served_from`.

An ecosystem this module cannot parse produces NO findings rather than wrong ones. A missing answer is
visible; a confident wrong answer is not.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from pydantic import BaseModel

#: Python's own modules, which no manifest declares: those of the Python this runs on, and those that were taken out of it.
PYTHON_STDLIB: Final[frozenset[str]] = frozenset(sys.stdlib_module_names) | frozenset(
    "aifc asynchat asyncore audioop cgi cgitb chunk crypt distutils imghdr imp mailcap msilib nis nntplib ossaudiodev pipes "
    "smtpd sndhdr spwd sunau telnetlib uu xdrlib".split()
)


NODE_BUILTINS: Final[frozenset[str]] = frozenset(
    {
        "assert",
        "buffer",
        "child_process",
        "cluster",
        "console",
        "crypto",
        "dgram",
        "dns",
        "events",
        "fs",
        "http",
        "http2",
        "https",
        "module",
        "net",
        "os",
        "path",
        "perf_hooks",
        "process",
        "querystring",
        "readline",
        "stream",
        "string_decoder",
        "timers",
        "tls",
        "tty",
        "url",
        "util",
        "v8",
        "vm",
        "worker_threads",
        "zlib",
    }
)

GO_STDLIB_PREFIXES: Final[tuple[str, ...]] = (
    "archive/",
    "bufio",
    "bytes",
    "compress/",
    "container/",
    "context",
    "crypto",
    "crypto/",
    "database/",
    "encoding",
    "encoding/",
    "errors",
    "flag",
    "fmt",
    "go/",
    "hash",
    "hash/",
    "html",
    "html/",
    "image",
    "io",
    "io/",
    "log",
    "log/",
    "math",
    "math/",
    "mime",
    "mime/",
    "net",
    "net/",
    "os",
    "os/",
    "path",
    "path/",
    "reflect",
    "regexp",
    "runtime",
    "sort",
    "strconv",
    "strings",
    "sync",
    "sync/",
    "syscall",
    "testing",
    "text/",
    "time",
    "unicode",
    "unicode/",
    "unsafe",
)


class DependencyVersion(BaseModel):
    """A version, and how firmly it is known."""

    #: "exact" from a lockfile, "constrained" from a manifest, "unknown" when neither says.
    confidence: str
    #: The value verbatim. Empty when `confidence` is "unknown" — never a substitute.
    value: str = ""
    #: The file the answer came from, so it can be checked. Empty when unknown.
    source: str = ""

    model_config = {"frozen": True}


class DependencyFacts(BaseModel):
    """What the code imports, what the manifests declare, and where they disagree."""

    ecosystem: str
    manifest_path: str = ""
    lockfile_path: str = ""
    #: Third-party packages the code imports, sorted.
    imported: tuple[str, ...] = ()
    #: Packages a manifest declares, sorted.
    declared: tuple[str, ...] = ()
    #: Imported and not declared. The stronger finding: the build is already broken elsewhere.
    undeclared: tuple[str, ...] = ()
    #: Declared and not imported anywhere.
    unused: tuple[str, ...] = ()
    #: Declared packages whose version is a floating constraint or absent entirely.
    unpinned: tuple[str, ...] = ()
    versions: Mapping[str, DependencyVersion] = {}

    model_config = {"frozen": True}


def _python_package(specifier: str) -> str:
    """`fastapi.FastAPI` -> `fastapi`, `a.b.c` -> `a`. Which distribution that comes from is `_python_provides`' question."""
    return specifier.split(".", 1)[0].strip().lower().replace("_", "-")


def _node_package(specifier: str) -> str:
    """`node:http` -> `http`, `@scope/pkg/sub` -> `@scope/pkg`, `pkg/sub` -> `pkg`."""
    cleaned = specifier.removeprefix("node:").strip()
    if cleaned.startswith("@"):
        parts = cleaned.split("/")
        return "/".join(parts[:2]).lower()
    return cleaned.split("/", 1)[0].lower()


def _is_relative(specifier: str) -> bool:
    return specifier.startswith((".", "/")) or specifier.startswith("..")


#: File extensions that belong to each ecosystem.
#:
#: WHY AN IMPORT HAS TO BE ATTRIBUTED AT ALL. Without this, every unresolved specifier is offered to
#: every ecosystem — and `fastapi` is a perfectly valid npm package name, so a pure Python project was
#: reported as having Node imports that no `package.json` declared, and `dependency_manifest_present`
#: was emitted twice. A finding about nothing is worse than no finding.
#:
#: The importing FILE decides. A `.py` file's imports are Python imports whatever they are called.
ECOSYSTEM_EXTENSIONS: Final[Mapping[str, tuple[str, ...]]] = {
    "python": (".py", ".pyi"),
    "node": (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"),
    "go": (".go",),
    "rust": (".rs",),
    "ruby": (".rb",),
    "php": (".php",),
}


def _belongs_to(ecosystem: str, source_path: str) -> bool:
    """Whether a file of this path is one this ecosystem's imports come from."""
    suffixes = ECOSYSTEM_EXTENSIONS.get(ecosystem, ())
    return bool(suffixes) and source_path.replace("\\", "/").lower().endswith(suffixes)


def imported_packages(ecosystem: str, specifiers: Iterable[tuple[str, str, bool]]) -> tuple[str, ...]:
    """Third-party package names from `(source_path, raw_specifier, resolved)` rows.

    `resolved=True` means the import pointed at another file in this repository, so it is not a
    dependency. Relative specifiers and standard-library names are excluded for the same reason: they
    are not things a manifest should declare.

    The FIRST member is the path of the file the import appears in, and it is what decides which
    ecosystem the import belongs to. Attributing by the specifier's shape instead is not possible: the
    same string is a legal package name in more than one ecosystem.
    """
    found: set[str] = set()
    for source_path, specifier, resolved in specifiers:
        if resolved or not specifier or _is_relative(specifier):
            continue
        if not _belongs_to(ecosystem, source_path):
            continue
        if ecosystem == "python":
            name = _python_package(specifier)
            if name and name.replace("-", "_") not in PYTHON_STDLIB and name not in PYTHON_STDLIB:
                found.add(name)
        elif ecosystem == "node":
            name = _node_package(specifier)
            if name and name not in NODE_BUILTINS and not specifier.startswith("node:"):
                found.add(name)
        elif ecosystem == "go":
            name = specifier.strip()
            if name and not name.startswith(GO_STDLIB_PREFIXES) and "." in name.split("/", 1)[0]:
                # A Go import path is third-party only when its first segment is a domain. `fmt` is
                # stdlib; `github.com/x/y` is not.
                found.add(name)
    return tuple(sorted(found))


#: What is imported under a name that its distribution does not show, and no rule in `_python_provides` can work out.
_PROVIDED_BY: Final[Mapping[str, tuple[str, ...]]] = {
    "attr": ("attrs",),
    "bs4": ("beautifulsoup4",),
    "corsheaders": ("django-cors-headers",),
    "crypto": ("pycryptodome", "pycryptodomex", "pycrypto"),
    "cv2": ("opencv-python", "opencv-python-headless", "opencv-contrib-python", "opencv-contrib-python-headless"),
    "dns": ("dnspython",),
    "fitz": ("pymupdf",),
    "gi": ("pygobject",),
    "git": ("gitpython",),
    "mpl-toolkits": ("matplotlib",),
    "mysqldb": ("mysqlclient",),
    "oauth2-provider": ("django-oauth-toolkit",),
    "pil": ("pillow",),
    "pkg-resources": ("setuptools",),
    "rest-framework": ("djangorestframework",),
    "skimage": ("scikit-image",),
    "sklearn": ("scikit-learn",),
    "win32api": ("pywin32",),
    "yaml": ("pyyaml",),
}
#: What arrives with another package and is meant to be used from there.
_COMES_WITH: Final[Mapping[str, tuple[str, ...]]] = {
    "anthropic": ("httpx", "pydantic"),
    "boto3": ("botocore", "s3transfer"),
    "celery": ("kombu", "billiard"),
    "django": ("asgiref", "sqlparse"),
    "fastapi": ("pydantic", "starlette", "anyio"),
    "flask": ("werkzeug", "jinja2", "click", "markupsafe", "itsdangerous"),
    "httpx": ("httpcore", "anyio", "certifi"),
    "jest": ("@jest/globals",),
    "keras": ("numpy",),
    "lightgbm": ("numpy", "scipy"),
    "matplotlib": ("numpy",),
    "next": ("server-only", "client-only"),
    "openai": ("httpx", "pydantic"),
    "pandas": ("numpy", "dateutil", "pytz"),
    "requests": ("urllib3", "certifi"),
    "scikit-learn": ("numpy", "scipy", "joblib"),
    "scipy": ("numpy",),
    "sqlmodel": ("sqlalchemy", "pydantic"),
    "starlette": ("anyio",),
    "streamlit": ("pandas", "numpy"),
    "tensorflow": ("numpy", "keras"),
    "transformers": ("huggingface-hub", "tokenizers", "numpy"),
    "xgboost": ("numpy", "scipy"),
}
#: Used without ever being imported: drivers an address names, servers, plugins, and what another package loads by itself.
_USED_UNSEEN: Final[frozenset[str]] = frozenset(
    "aiomysql aiosqlite asyncpg autoprefixer better-sqlite3 daphne email-validator fastparquet greenlet gunicorn h5py httptools "
    "hypercorn lxml mysql2 mysqlclient openpyxl pg pip postcss psycopg psycopg-binary psycopg2 psycopg2-binary pyarrow pymysql "
    "python-multipart react-dom setuptools sharp sqlite3 tabulate tailwindcss typescript tzdata uvicorn uvloop wheel whitenoise "
    "xlrd xlsxwriter".split()
)
_TOOLING: Final = re.compile(r"^(?:@types/|@babel/|babel-|eslint|@eslint/|prettier|postcss|tailwind|@tailwindcss/)")
#: Directories that hold other people's manifests.
_VENDORED: Final = re.compile(r"(?:^|/)(?:node_modules|vendor|\.?venv|site-packages|dist|build)/")


def _python_provides(distribution: str, imported: str) -> bool:
    """Whether installing `distribution` makes `imported` importable, as far as the names can tell."""
    return (
        distribution == imported
        or distribution.startswith(f"{imported}-")
        or (len(imported) > 2 and imported in distribution.split("-"))
        or distribution in (f"py{imported}", f"{imported}py", *_PROVIDED_BY.get(imported, ()))
    )


def _provides(ecosystem: str, declared: str, imported: str) -> bool:
    if ecosystem == "python":
        return _python_provides(declared, imported)
    return declared in (imported, f"@types/{imported.removeprefix('@').replace('/', '__')}")


def _available(ecosystem: str, installed: set[str], imported: str) -> bool:
    if imported in installed:
        return True
    if ecosystem == "go":
        # A module holds every package below its own path.
        parts = imported.split("/")
        return any("/".join(parts[:end]) in installed for end in range(len(parts) - 1, 0, -1))
    return any(_provides(ecosystem, name, imported) or imported in _COMES_WITH.get(name, ()) for name in installed)


def _own_code(ecosystem: str, paths: Sequence[str], bodies: Mapping[str, str]) -> tuple[str, ...]:
    """The beginnings of an import that lead to the project's own code, although they look like a package."""
    if ecosystem == "go":
        return tuple(m for body in bodies.values() for m in re.findall(r"(?m)^module\s+(\S+)", body))
    if ecosystem != "node":
        return ()
    own = ["@/", "~", "#", "$"]
    for path, body in bodies.items():
        name = path.rsplit("/", 1)[-1]
        if name == "package.json":
            own += re.findall(r'(?m)^\s*\{?\s*"name"\s*:\s*"([^"]+)"', body)[:1]
        elif re.fullmatch(r"[tj]sconfig[\w.-]*\.json", name):
            if aliases := re.search(r'"paths"\s*:\s*\{(.*?)\}', body, re.S):
                own += [key.rstrip("*") for key in re.findall(r'"([^"]+)"\s*:\s*\[', aliases[1]) if key != "*"]
            if '"baseUrl"' in body:
                own += [f"{part}/" for path in paths for part in path.replace("\\", "/").split("/")[:-1]]
    return tuple(dict.fromkeys(own))


def _locked(lockfile: str, body: str) -> set[str]:
    """The names in a lockfile: everything that is really installed, asked for or not."""
    if lockfile.endswith("package-lock.json"):
        return set(re.findall(r'"(?:[^"]*/)?node_modules/((?:@[^/"]+/)?[^/"]+)"\s*:', body))
    if lockfile.endswith(("pnpm-lock.yaml", "yarn.lock")):
        return set(re.findall(r"(?m)^\s*[\"'/]*((?:@[\w.-]+/)?[\w.-]+)@", body))
    if lockfile.endswith("go.sum"):
        return set(re.findall(r"(?m)^(\S+)\s+v", body))
    names = re.findall(r'(?m)^name\s*=\s*"([^"]+)"', body) or re.findall(r"(?m)^([A-Za-z0-9._-]+)==", body)
    return {name.lower().replace("_", "-") for name in names}


def _parse_requirements(body: str) -> dict[str, DependencyVersion]:
    """`requirements.txt`, keeping the operator's own constraint verbatim."""
    out: dict[str, DependencyVersion] = {}
    for line in body.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped.startswith("-"):
            continue
        match = re.match(r"^([A-Za-z0-9._-]+)\s*(\[.*?\])?\s*(.*)$", stripped)
        if not match:
            continue
        name = match.group(1).lower().replace("_", "-")
        constraint = (match.group(3) or "").strip()
        if constraint.startswith("=="):
            out[name] = DependencyVersion(confidence="exact", value=constraint, source="requirements.txt")
        elif constraint:
            out[name] = DependencyVersion(confidence="constrained", value=constraint, source="requirements.txt")
        else:
            # Named with no constraint at all. NOT invented: reported as unknown, which is what makes
            # `unpinned` a real finding rather than a style note.
            out[name] = DependencyVersion(confidence="unknown", source="requirements.txt")
    return out


def _parse_pyproject(body: str) -> dict[str, DependencyVersion]:
    try:
        document = tomllib.loads(body)
    except (tomllib.TOMLDecodeError, ValueError):
        # An unparseable manifest yields nothing rather than a partial reading. A half-parsed
        # dependency list would report the rest of the file's packages as undeclared.
        return {}
    out: dict[str, DependencyVersion] = {}
    project = document.get("project")
    entries = project.get("dependencies") if isinstance(project, Mapping) else None
    for entry in entries or []:
        if not isinstance(entry, str):
            continue
        match = re.match(r"^([A-Za-z0-9._-]+)\s*(\[.*?\])?\s*(.*)$", entry.strip())
        if not match:
            continue
        name = match.group(1).lower().replace("_", "-")
        constraint = (match.group(3) or "").strip()
        confidence = "exact" if constraint.startswith("==") else ("constrained" if constraint else "unknown")
        out[name] = DependencyVersion(confidence=confidence, value=constraint, source="pyproject.toml")
    return out


def _parse_package_json(body: str) -> tuple[dict[str, DependencyVersion], dict[str, DependencyVersion]]:
    """`(runtime, dev)`, kept apart because collapsing them is the mistake this exists to avoid.

    A manifest that promotes every devDependency to a runtime dependency ships a test runner into a
    production image, and it is hard to undo later because nothing records which were which.
    """
    try:
        document = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return {}, {}
    if not isinstance(document, Mapping):
        return {}, {}

    def read(section: str) -> dict[str, DependencyVersion]:
        block = document.get(section)
        if not isinstance(block, Mapping):
            return {}
        out: dict[str, DependencyVersion] = {}
        for name, constraint in block.items():
            text = str(constraint).strip()
            exact = bool(re.fullmatch(r"\d+\.\d+\.\d+", text))
            out[str(name).lower()] = DependencyVersion(
                confidence="exact" if exact else ("constrained" if text else "unknown"),
                value=text,
                source="package.json",
            )
        return out

    # Whoever installs a package brings its peers, so they are there to import and not this manifest's to use.
    return read("dependencies"), {
        **read("optionalDependencies"),
        **read("peerDependencies"),
        **read("devDependencies"),
    }


def _parse_go_mod(body: str) -> dict[str, DependencyVersion]:
    """`go.mod` require directives. A Go module version is always exact by construction."""
    out: dict[str, DependencyVersion] = {}
    in_block = False
    for line in body.splitlines():
        stripped = line.split("//", 1)[0].strip()
        if stripped.startswith("require ("):
            in_block = True
            continue
        if in_block and stripped == ")":
            in_block = False
            continue
        candidate = (
            stripped.removeprefix("require ").strip()
            if stripped.startswith("require ")
            else (stripped if in_block else "")
        )
        if not candidate:
            continue
        parts = candidate.split()
        if len(parts) >= 2:
            out[parts[0]] = DependencyVersion(confidence="exact", value=parts[1], source="go.mod")
    return out


_REQUIREMENT: Final = re.compile(
    r"[\"']([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*([<>=!~][^\"';]*)?(?:;[^\"']*)?[\"']"
)


def _parse_setup(body: str) -> dict[str, DependencyVersion]:
    """The lists in a `setup.py`, read and not run."""
    lists = re.findall(r"(?:install_requires|extras_require|tests_require)\s*=\s*(\[.*?\]|\{.*?\})", body, re.S)
    return _parse_requirements(
        "\n".join(f"{name}{limit}" for part in lists for name, limit in _REQUIREMENT.findall(part))
    )


def _parse_pipfile(body: str) -> dict[str, DependencyVersion]:
    try:
        document = tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return {}
    wanted = {**(document.get("dev-packages") or {}), **(document.get("packages") or {})}
    lines = [f"{name}{limit if isinstance(limit, str) and limit != '*' else ''}" for name, limit in wanted.items()]
    return _parse_requirements("\n".join(lines))


def _parse_conda(body: str) -> dict[str, DependencyVersion]:
    entries = re.findall(r"(?m)^\s*-\s+(?:[\w-]+::)?([A-Za-z0-9._-]+)\s*(=[^\s#]*|[<>~!][^\s#]*)?\s*(?:#.*)?$", body)
    return _parse_requirements(
        "\n".join(f"{name}{'==' + v.strip('=') if v.startswith('=') else v}" for name, v in entries)
    )


def _python_manifest(path: str, body: str) -> dict[str, DependencyVersion]:
    name = path.rsplit("/", 1)[-1].lower()
    if name == "pyproject.toml":
        return _parse_pyproject(body)
    if name == "pipfile":
        return _parse_pipfile(body)
    if name in {"setup.py", "setup.cfg"}:
        return _parse_setup(body) if name == "setup.py" else _parse_requirements(re.sub(r"(?m)^\S.*$", "", body))
    return _parse_conda(body) if name.startswith("environment.") else _parse_requirements(body)


_NOTHING: Final = re.compile(r"(?!)")
#: Every file of an ecosystem that declares something, wherever it lies. A repository can hold several projects.
_DECLARES: Final[Mapping[str, re.Pattern[str]]] = {
    "python": re.compile(
        r"(?:^|/)(?:pyproject\.toml|setup\.(?:py|cfg)|pipfile|environment\.ya?ml|requirements[\w.-]*\.(?:txt|in)|requirements/[\w.-]+\.(?:txt|in))$",
        re.I,
    ),
    "node": re.compile(r"(?:^|/)package\.json$"),
    "go": re.compile(r"(?:^|/)go\.mod$"),
}

#: Manifest and lockfile names per ecosystem, in the order they are preferred.
ECOSYSTEM_FILES: Final[Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "python": (("pyproject.toml", "requirements.txt"), ("uv.lock", "poetry.lock", "requirements.lock")),
    "node": (("package.json",), ("pnpm-lock.yaml", "package-lock.json", "yarn.lock")),
    "go": (("go.mod",), ("go.sum",)),
    "rust": (("Cargo.toml",), ("Cargo.lock",)),
    "ruby": (("Gemfile",), ("Gemfile.lock",)),
    "php": (("composer.json",), ("composer.lock",)),
}


def _find(paths: Sequence[str], names: Iterable[str]) -> str:
    lowered = {path.replace("\\", "/").lower(): path.replace("\\", "/") for path in paths}
    for name in names:
        for lower, original in sorted(lowered.items(), key=lambda item: (item[0].count("/"), item[0])):
            if lower == name.lower() or lower.endswith("/" + name.lower()):
                return original
    return ""


def reconcile(
    *,
    ecosystem: str,
    paths: Sequence[str],
    contents: Mapping[str, str],
    specifiers: Iterable[tuple[str, str, bool]],
) -> DependencyFacts | None:
    """Compare imports against declarations for one ecosystem, or return None when it cannot be judged.

    None means "this module cannot answer for this ecosystem", which is different from "there is nothing
    wrong" and is why the caller emits no check rather than a passing one.
    """
    if ecosystem not in ECOSYSTEM_FILES:
        return None
    manifest_names, lock_names = ECOSYSTEM_FILES[ecosystem]
    manifest_path = _find(paths, manifest_names)
    lockfile_path = _find(paths, lock_names)

    imported = imported_packages(ecosystem, specifiers)
    if not manifest_path:
        # Nothing declares anything, so everything imported is undeclared. That is a true and useful
        # finding rather than an inability to answer.
        return DependencyFacts(
            ecosystem=ecosystem,
            lockfile_path=lockfile_path,
            imported=imported,
            undeclared=imported,
        )

    def body_of(path: str) -> str:
        return contents.get(path.lower(), "") or contents.get(path, "")

    slashed = [path.replace("\\", "/") for path in paths]
    declaring = [p for p in slashed if _DECLARES.get(ecosystem, _NOTHING).search(p) and not _VENDORED.search(p)]
    bodies = {path: body_of(path) for path in declaring}
    if manifest_path not in bodies or not all(bodies.values()):
        # A manifest is indexed but its body was not loaded, so declarations are unknown. Reporting
        # every import as undeclared here would be an artefact of what was loaded, not a fact about the
        # repository.
        return None

    runtime: dict[str, DependencyVersion] = {}
    #: Declared for the people who work on it. Correct to import, and no surprise when nothing does.
    aside: dict[str, DependencyVersion] = {}
    for path, body in bodies.items():
        if ecosystem == "python":
            target = aside if re.search(r"dev|test|lint|docs", path.rsplit("/", 1)[-1].lower()) else runtime
            target.update(_python_manifest(path, body))
        elif ecosystem == "node":
            direct, dev = _parse_package_json(body)
            runtime.update(direct)
            aside.update(dev)
        else:
            runtime.update(_parse_go_mod(body))
    everything = {**aside, **runtime}
    if not everything:
        return None

    settings = {p: body_of(p) for p in slashed if re.search(r"(?:^|/)[tj]sconfig[\w.-]*\.json$", p)}
    own = _own_code(ecosystem, slashed, {**bodies, **settings})
    imported = imported_packages(
        ecosystem, [row for row in specifiers if not (own and row[1].startswith(own) and not row[2])]
    )
    installed = {*everything, *(_locked(lockfile_path, body_of(lockfile_path)) if lockfile_path else ())}
    unseen = {
        name
        for name in (runtime if ecosystem != "go" else ())
        if not any(_provides(ecosystem, name, used) for used in imported)
        and name not in _USED_UNSEEN
        and not _TOOLING.match(name)
    }
    for path, body in contents.items():
        if not unseen:
            break
        if path in {p.lower() for p in (*declaring, lockfile_path)}:
            # What a manifest runs is a use of it. What it declares is not.
            body = " ".join(re.findall(r'"scripts"\s*:\s*\{(.*?)\}', body, re.S))
        lowered = body.lower()
        unseen = {name for name in unseen if name not in lowered and name.replace("-", "_") not in lowered}

    return DependencyFacts(
        ecosystem=ecosystem,
        manifest_path=manifest_path,
        lockfile_path=lockfile_path,
        imported=imported,
        declared=tuple(sorted(everything)),
        undeclared=tuple(name for name in imported if not _available(ecosystem, installed, name)),
        # Of Go nothing is said: `go mod tidy` removes what nothing imports, and lists what the modules themselves need.
        unused=tuple(sorted(unseen)),
        unpinned=tuple(
            sorted(name for name, version in everything.items() if version.confidence != "exact" and not lockfile_path)
        ),
        versions=everything,
    )
