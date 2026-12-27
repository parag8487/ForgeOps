# SPDX-License-Identifier: Apache-2.0
"""Which files of a workspace may leave the computer: what the project ignores, and what looks like a secret, may not."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import pathspec
except ImportError:
    pathspec = None

logger = logging.getLogger(__name__)


class WorkspacePackagingError(RuntimeError):
    """Raised when workspace file collection fails due to size limits, security violations, or unreadable files."""

    pass


@dataclass
class TargetPackagingLimits:
    """Explicit packaging size and count policies distinguishing provider-enforced constraints from internal safety policies.

    Classification:
    - github single file (100 MB): Documented provider-enforced hard ceiling (pushes blocked without Git LFS).
    - github total bytes (500 MB): ForgeOps internal safety policy (guards against Git Data API payload truncation and timeouts).
    - vercel single file (100 MB): Documented provider limit on Hobby accounts (100 MB total source files) and recommended individual file ceiling.
    - vercel total bytes (250 MB): ForgeOps internal safety policy aligned with standard Vercel Function uncompressed bundle ceiling (250 MB).
    - docker single file (500 MB) & total context (1 GB): ForgeOps internal resource safety policies to protect worker disk and daemon communication.
    - generic (10 MB / 50 MB / 5,000 files): ForgeOps baseline internal safety policies.
    """

    target: str
    max_single_file_bytes: int
    max_total_bytes: int
    max_file_count: int
    single_file_enforced_by_provider: bool = False
    total_bytes_enforced_by_provider: bool = False


TARGET_PACKAGING_LIMITS: dict[str, TargetPackagingLimits] = {
    "vercel": TargetPackagingLimits(
        target="vercel",
        max_single_file_bytes=100
        * 1024
        * 1024,  # 100 MB per file (provider limit for Hobby total sources / recommended individual file ceiling)
        max_total_bytes=250
        * 1024
        * 1024,  # 250 MB total (ForgeOps internal safety policy aligned with Vercel Function uncompressed limit)
        max_file_count=10_000,  # 10,000 files per deployment (ForgeOps internal safety policy)
        single_file_enforced_by_provider=True,
        total_bytes_enforced_by_provider=False,
    ),
    "github": TargetPackagingLimits(
        target="github",
        max_single_file_bytes=100 * 1024 * 1024,  # 100 MB per blob (documented GitHub hard limit without Git LFS)
        max_total_bytes=500 * 1024 * 1024,  # 500 MB total repository sync (ForgeOps internal safety policy)
        max_file_count=25_000,  # 25,000 files per tree (ForgeOps internal safety policy)
        single_file_enforced_by_provider=True,
        total_bytes_enforced_by_provider=False,
    ),
    "docker": TargetPackagingLimits(
        target="docker",
        max_single_file_bytes=500 * 1024 * 1024,  # 500 MB per file (ForgeOps internal resource safety policy)
        max_total_bytes=1024 * 1024 * 1024,  # 1 GB context tarball limit (ForgeOps internal resource safety policy)
        max_file_count=50_000,  # 50,000 files (ForgeOps internal safety policy)
        single_file_enforced_by_provider=False,
        total_bytes_enforced_by_provider=False,
    ),
    "generic": TargetPackagingLimits(
        target="generic",
        max_single_file_bytes=10 * 1024 * 1024,  # 10 MB default single file limit (ForgeOps internal baseline policy)
        max_total_bytes=50 * 1024 * 1024,  # 50 MB default total workspace payload (ForgeOps internal baseline policy)
        max_file_count=5_000,  # 5,000 files (ForgeOps internal baseline policy)
        single_file_enforced_by_provider=False,
        total_bytes_enforced_by_provider=False,
    ),
}


@dataclass
class WorkspaceFileMetadata:
    """Metadata-first representation of a deployable workspace file."""

    rel_path: str
    full_path: Path
    size: int
    sha1: str | None = None


def compute_file_sha1(path: Path) -> str:
    """Computes the SHA-1 hex digest of a file in 64 KB streaming chunks to avoid buffering large files in RAM."""
    h = hashlib.sha1()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def resolve_application_root(
    workspace_path: Path,
    configured_root: str | None = None,
    target: str = "generic",
) -> Path:
    """Resolves the effective application root directory within a workspace.

    Supports:
    1. Explicit application_root / root_directory configuration with path containment validation.
    2. Monorepo autodiscovery: if root directory has no buildable files but a single distinct
       subfolder contains package.json, Dockerfile, requirements.txt, or index.html.
    """
    if not workspace_path.exists():
        return workspace_path

    try:
        resolved_ws = workspace_path.resolve()
    except Exception:
        resolved_ws = workspace_path

    if configured_root:
        candidate = (workspace_path / configured_root).resolve()
        try:
            if not candidate.is_relative_to(resolved_ws):
                logger.warning(
                    "Configured application_root '%s' attempts directory traversal outside workspace boundary",
                    configured_root,
                )
                return workspace_path
        except Exception:
            return workspace_path
        if candidate.is_dir():
            return candidate
        logger.warning(
            "Configured application_root '%s' does not exist as a directory; falling back to root",
            configured_root,
        )
        return workspace_path

    # Autodetection for monorepo setups
    root_markers = ["package.json", "requirements.txt", "pyproject.toml", "index.html"]
    # Vercel builds the application itself. A Dockerfile says nothing about where that is.
    root_markers += ["vercel.json"] if target == "vercel" else ["Dockerfile", "compose.yaml"]
    if any((workspace_path / m).is_file() for m in root_markers):
        return workspace_path

    candidates: list[Path] = []
    try:
        for entry in workspace_path.iterdir():
            if not entry.is_dir() or entry.name in IGNORED_DIRS_FOR_SYNC or entry.name.startswith("."):
                continue
            if any((entry / m).is_file() for m in root_markers):
                candidates.append(entry)
    except Exception:
        return workspace_path

    if len(candidates) == 1:
        logger.info(
            "Auto-detected monorepo application root at '%s' for target '%s'",
            candidates[0].relative_to(workspace_path).as_posix(),
            target,
        )
        return candidates[0]

    return workspace_path


IGNORED_DIRS_FOR_SYNC: set[str] = {
    ".git",
    "node_modules",
    ".next",
    ".nuxt",
    ".output",
    "dist",
    "build",
    "out",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".coverage",
    ".cache",
    ".turbo",
    ".parcel-cache",
    ".svelte-kit",
    ".idea",
    ".vscode",
    ".forgeops",
    ".svn",
    ".hg",
    "bower_components",
}

IGNORED_FILES_FOR_SYNC: set[str] = {
    ".DS_Store",
    "thumbs.db",
    "desktop.ini",
    "npm-debug.log",
    "yarn-debug.log",
    "yarn-error.log",
    "pnpm-debug.log",
}

SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    # Private keys and certificates
    "*.pem",
    "*.key",
    "*.pkcs12",
    "*.pfx",
    "*.p12",
    "*.crt",
    "*.cer",
    "*.der",
    "*.p8",
    "*.asc",
    "*.kdbx",
    "*.ovpn",
    # SSH keys and host files
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "known_hosts*",
    "authorized_keys*",
    # HTTP and net credentials
    ".htpasswd",
    ".netrc",
)

SENSITIVE_FILENAME_REGEX = re.compile(
    r"^(?:client" + r"_secret|service[-_]account|credentials|secrets?)(?:[-_.].*)?\.(?:json|yaml|yml)$",
    re.IGNORECASE,
)


class GitIgnoreRule:
    """Represents a single parsed .gitignore / .vercelignore rule."""

    def __init__(
        self,
        raw_pattern: str,
        base_prefix: str,
        directory_only: bool,
        negated: bool,
        anchored: bool,
        regex: re.Pattern[str],
    ) -> None:
        self.raw_pattern = raw_pattern
        self.base_prefix = base_prefix.rstrip("/")
        self.directory_only = directory_only
        self.negated = negated
        self.anchored = anchored
        self.regex = regex

    @classmethod
    def parse(cls, line: str, base_prefix: str = "") -> GitIgnoreRule | None:
        line = line.strip()
        if not line or line.startswith("#"):
            return None

        negated = False
        if line.startswith("!"):
            negated = True
            line = line[1:].strip()
            if not line:
                return None

        directory_only = False
        if line.endswith("/"):
            directory_only = True
            line = line[:-1]
            if not line:
                return None

        if line.startswith("/"):
            anchored = True
            line = line[1:]
        elif "/" in line:
            anchored = True
        else:
            anchored = False

        regex = cls._pattern_to_regex(line, anchored)
        return cls(
            raw_pattern=line,
            base_prefix=base_prefix,
            directory_only=directory_only,
            negated=negated,
            anchored=anchored,
            regex=regex,
        )

    @classmethod
    def _pattern_to_regex(cls, pat: str, anchored: bool) -> re.Pattern[str]:
        parts: list[str] = []
        i = 0
        n = len(pat)
        while i < n:
            c = pat[i]
            if c == "*":
                if i + 1 < n and pat[i + 1] == "*":
                    i += 2
                    if i < n and pat[i] == "/":
                        i += 1
                        parts.append("(?:.+/)?")
                    else:
                        parts.append(".*")
                else:
                    parts.append("[^/]*")
                    i += 1
            elif c == "?":
                parts.append("[^/]")
                i += 1
            elif c == "[":
                j = i + 1
                if j < n and pat[j] in ("!", "^"):
                    j += 1
                if j < n and pat[j] == "]":
                    j += 1
                while j < n and pat[j] != "]":
                    j += 1
                if j >= n:
                    parts.append(re.escape("["))
                    i += 1
                else:
                    group = pat[i + 1 : j].replace("\\", "\\\\")
                    i = j + 1
                    if group[0] in ("!", "^"):
                        group = "^" + group[1:]
                    parts.append(f"[{group}]")
            else:
                parts.append(re.escape(c))
                i += 1

        pattern_regex = "".join(parts)
        if anchored:
            full_regex = f"^{pattern_regex}$"
        else:
            full_regex = f"(?:^|/){pattern_regex}$"

        return re.compile(full_regex)

    def matches(self, rel_posix: str, is_dir: bool) -> bool:
        if self.directory_only and not is_dir:
            return False

        if self.anchored:
            return bool(self.regex.match(rel_posix))
        else:
            filename = rel_posix.split("/")[-1]
            if self.regex.search(rel_posix) or self.regex.match(filename):
                return True
            return False


class GitIgnoreMatcher:
    """Manages a collection of GitIgnoreRule objects with support for ordering and negations."""

    def __init__(self, rules: list[GitIgnoreRule]) -> None:
        self.rules = list(rules)

    @classmethod
    def from_lines(cls, lines: list[str], base_prefix: str = "") -> GitIgnoreMatcher:
        rules: list[GitIgnoreRule] = []
        for line in lines:
            rule = GitIgnoreRule.parse(line, base_prefix=base_prefix)
            if rule:
                rules.append(rule)
        return cls(rules)

    def match_file(self, rel_posix: str, is_dir: bool = False) -> bool:
        matched = False
        for rule in self.rules:
            if rule.matches(rel_posix, is_dir=is_dir):
                matched = not rule.negated
        return matched


def check_ignored_path(
    rel_path: str | Path,
    ignore_specs_or_ws: list[tuple[str, Any]] | Path | None = None,
    is_dir: bool = False,
) -> tuple[bool, str | None]:
    """Checks whether a relative path or its parents match ignored or sensitive patterns.

    Returns:
        (is_ignored, reason)
    """
    if isinstance(rel_path, str):
        rel_path_obj = Path(rel_path)
        posix_rel = rel_path.replace("\\", "/")
    else:
        rel_path_obj = rel_path
        posix_rel = rel_path.as_posix()

    active_specs: list[tuple[str, Any]] = []
    if isinstance(ignore_specs_or_ws, list):
        active_specs = ignore_specs_or_ws
    elif isinstance(ignore_specs_or_ws, Path):
        for ign_name in (".gitignore", ".vercelignore", ".dockerignore"):
            ign_f = ignore_specs_or_ws / ign_name
            if ign_f.is_file():
                try:
                    lines = ign_f.read_text(encoding="utf-8", errors="replace").splitlines()
                    matcher = GitIgnoreMatcher.from_lines(lines)
                    active_specs.append(("", matcher))
                except Exception:
                    pass

    for part in rel_path_obj.parts[:-1]:
        if part in IGNORED_DIRS_FOR_SYNC:
            return True, "ignored_directory"

    filename = rel_path_obj.name

    if filename in IGNORED_FILES_FOR_SYNC:
        return True, "ignored_junk_file"

    if filename.startswith(".env") or filename == ".env" or filename.endswith(".env"):
        return True, "environment_file"

    # Defense-in-depth: sensitive keys and certificates
    for pat in SENSITIVE_FILE_PATTERNS:
        if fnmatch.fnmatch(filename, pat):
            return True, "sensitive_key_or_cert_pattern"

    # Defense-in-depth: credential files
    if SENSITIVE_FILENAME_REGEX.match(filename):
        return True, "sensitive_credentials_file_pattern"

    # Evaluate .gitignore / .vercelignore specs
    if active_specs:
        for base_prefix, spec in reversed(active_specs):
            path_for_spec = (
                posix_rel
                if not base_prefix
                else (posix_rel[len(base_prefix) + 1 :] if posix_rel.startswith(base_prefix + "/") else "")
            )
            if not path_for_spec:
                continue
            if hasattr(spec, "match_file"):
                try:
                    if spec.match_file(path_for_spec, is_dir=is_dir):
                        return True, "git_or_vercel_ignore_rule"
                except TypeError:
                    if spec.match_file(path_for_spec + ("/" if is_dir else "")):
                        return True, "git_or_vercel_ignore_rule"

    return False, None


def scan_workspace_manifest(
    workspace_path: Path,
    target: str = "generic",
    application_root: str | None = None,
    max_single_file_size: int | None = None,
    max_total_size: int | None = None,
    max_file_count: int | None = None,
    compute_sha1: bool = False,
) -> list[WorkspaceFileMetadata]:
    """Scans and validates workspace files metadata-first without buffering file contents in RAM.

    Enforces target-specific size, file count, security, and ignore rules.
    """
    manifest: list[WorkspaceFileMetadata] = []
    if not workspace_path.exists() or not workspace_path.is_dir():
        return manifest

    target_key = (target or "generic").lower()
    limits = TARGET_PACKAGING_LIMITS.get(target_key, TARGET_PACKAGING_LIMITS["generic"])
    effective_max_file = max_single_file_size if max_single_file_size is not None else limits.max_single_file_bytes
    effective_max_total = max_total_size if max_total_size is not None else limits.max_total_bytes
    effective_max_count = max_file_count if max_file_count is not None else limits.max_file_count

    effective_root = resolve_application_root(workspace_path, application_root, target=target_key)
    try:
        resolved_ws = effective_root.resolve()
    except Exception as exc:
        raise WorkspacePackagingError(f"Failed to resolve workspace path '{effective_root}': {exc}") from exc

    if target_key == "docker":
        ignore_filenames = (".dockerignore", ".gitignore")
    elif target_key == "vercel":
        ignore_filenames = (".vercelignore", ".gitignore")
    elif target_key == "github":
        ignore_filenames = (".gitignore",)
    else:
        ignore_filenames = (".gitignore", ".vercelignore", ".dockerignore")

    ignore_specs_by_dir: dict[str, Any] = {}

    def _load_dir_ignore_spec(dir_path: Path, rel_posix: str) -> Any | None:
        lines: list[str] = []
        for ign_name in ignore_filenames:
            ign_f = dir_path / ign_name
            if ign_f.is_file():
                try:
                    content = ign_f.read_text(encoding="utf-8", errors="replace")
                    lines.extend(content.splitlines())
                except Exception as e:
                    logger.warning("Failed to read ignore file %s: %s", ign_f, e)
        if lines:
            try:
                return GitIgnoreMatcher.from_lines(lines, base_prefix=rel_posix)
            except Exception as e:
                logger.warning("Failed to parse ignore rules from %s: %s", dir_path, e)
        return None

    total_size = 0
    file_count = 0

    for root, dirs, files in os.walk(effective_root, followlinks=False):
        try:
            curr_path = Path(root)
            rel_root = curr_path.relative_to(effective_root)
        except Exception:
            continue

        rel_root_posix = "" if str(rel_root) == "." else rel_root.as_posix()

        local_spec = _load_dir_ignore_spec(curr_path, rel_root_posix)
        if local_spec is not None:
            ignore_specs_by_dir[rel_root_posix] = local_spec

        active_specs: list[tuple[str, Any]] = []
        if "" in ignore_specs_by_dir:
            active_specs.append(("", ignore_specs_by_dir[""]))
        if rel_root_posix:
            parts = rel_root_posix.split("/")
            prefix = ""
            for p in parts:
                prefix = f"{prefix}/{p}" if prefix else p
                if prefix != "" and prefix in ignore_specs_by_dir:
                    active_specs.append((prefix, ignore_specs_by_dir[prefix]))

        filtered_dirs: list[str] = []
        for d in dirs:
            dir_full = curr_path / d
            if dir_full.is_symlink():
                try:
                    if not dir_full.resolve().is_relative_to(resolved_ws):
                        logger.warning(
                            "Skipping directory symlink '%s' pointing outside workspace boundary",
                            (rel_root / d).as_posix(),
                        )
                        continue
                except Exception:
                    continue

            rel_sub = rel_root / d if rel_root_posix else Path(d)
            if d in IGNORED_DIRS_FOR_SYNC:
                continue

            is_ign_dir = False
            dir_posix = rel_sub.as_posix()
            for base_prefix, spec in reversed(active_specs):
                path_for_spec = (
                    dir_posix
                    if not base_prefix
                    else (dir_posix[len(base_prefix) + 1 :] if dir_posix.startswith(base_prefix + "/") else "")
                )
                if not path_for_spec:
                    continue
                try:
                    if spec.match_file(path_for_spec, is_dir=True):
                        is_ign_dir = True
                        break
                except TypeError:
                    if spec.match_file(path_for_spec + "/"):
                        is_ign_dir = True
                        break

            if not is_ign_dir:
                filtered_dirs.append(d)

        dirs[:] = filtered_dirs

        for f in sorted(files):
            rel_file = rel_root / f if rel_root_posix else Path(f)
            posix_path = rel_file.as_posix()
            full_path = curr_path / f

            if full_path.is_symlink():
                try:
                    resolved_file = full_path.resolve()
                    if not resolved_file.is_relative_to(resolved_ws):
                        logger.warning(
                            "Skipping symlink '%s' pointing outside workspace boundary to '%s'",
                            posix_path,
                            resolved_file,
                        )
                        continue
                except Exception as exc:
                    logger.warning("Skipping unresolvable symlink '%s': %s", posix_path, exc)
                    continue

            if target_key == "docker" and (f == "Dockerfile" or f.startswith("Dockerfile.")):
                is_ign = False
                reason = None
            else:
                is_ign, reason = check_ignored_path(rel_file, active_specs)
            if is_ign:
                if reason in (
                    "sensitive_key_or_cert_pattern",
                    "sensitive_credentials_file_pattern",
                    "environment_file",
                ):
                    logger.info("Excluding sensitive workspace file: %s (reason: %s)", posix_path, reason)
                continue

            try:
                st = full_path.stat()
            except Exception as exc:
                raise WorkspacePackagingError(f"Failed to stat workspace file '{posix_path}': {exc}") from exc

            file_count += 1
            if file_count > effective_max_count:
                raise WorkspacePackagingError(
                    f"Workspace file count ({file_count}) exceeds maximum allowed limit (ForgeOps safety policy: {effective_max_count}) "
                    f"for target '{target_key}'. Exclude unnecessary files via ignore files."
                )

            if st.st_size > effective_max_file:
                size_mb = st.st_size / (1024 * 1024)
                max_mb = effective_max_file / (1024 * 1024)
                extra_hint = " Track with Git LFS or exclude via .gitignore." if target_key == "github" else ""
                policy_type = (
                    "provider-enforced limit" if limits.single_file_enforced_by_provider else "ForgeOps safety policy"
                )
                raise WorkspacePackagingError(
                    f"Workspace file '{posix_path}' ({size_mb:.2f} MB) exceeds maximum allowed individual file size "
                    f"({policy_type}: {max_mb:.1f} MB) for target '{target_key}'.{extra_hint} Large binary assets, "
                    f"datasets, or build artifacts must be excluded via ignore files or hosted externally."
                )

            if total_size + st.st_size > effective_max_total:
                curr_total_mb = (total_size + st.st_size) / (1024 * 1024)
                max_total_mb = effective_max_total / (1024 * 1024)
                policy_type = (
                    "provider-enforced limit" if limits.total_bytes_enforced_by_provider else "ForgeOps safety policy"
                )
                raise WorkspacePackagingError(
                    f"Total workspace size ({curr_total_mb:.2f} MB) exceeds maximum allowed limit "
                    f"({policy_type}: {max_total_mb:.1f} MB) for target '{target_key}' while processing '{posix_path}'. "
                    f"Exclude large files or build artifacts via ignore files before deployment."
                )

            f_sha = compute_file_sha1(full_path) if compute_sha1 else None
            total_size += st.st_size
            manifest.append(
                WorkspaceFileMetadata(
                    rel_path=posix_path,
                    full_path=full_path,
                    size=st.st_size,
                    sha1=f_sha,
                )
            )

    return manifest


def collect_workspace_files(
    workspace_path: Path,
    max_file_size: int | None = None,
    max_total_size: int | None = None,
    target: str = "generic",
    application_root: str | None = None,
) -> list[tuple[str, bytes]]:
    """Recursively collects relative file paths and raw bytes from workspace_path.

    Maintains backward compatibility by returning list of (posix_path, data_bytes),
    delegating scanning and limits enforcement to scan_workspace_manifest.
    """
    manifest = scan_workspace_manifest(
        workspace_path=workspace_path,
        target=target,
        application_root=application_root,
        max_single_file_size=max_file_size,
        max_total_size=max_total_size,
    )
    collected: list[tuple[str, bytes]] = []
    for item in manifest:
        try:
            data = item.full_path.read_bytes()
        except Exception as exc:
            raise WorkspacePackagingError(f"Failed to read workspace file '{item.rel_path}': {exc}") from exc
        collected.append((item.rel_path, data))
    return collected


def has_workspaces(folder: Path) -> bool:
    """Whether the packages of this folder are installed together, so that one of them alone cannot be built."""
    if (folder / "pnpm-workspace.yaml").is_file():
        return True
    try:
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(package, dict) and bool(package.get("workspaces"))


def detect_vercel_framework(workspace_path: Path) -> str | None:
    """Inspects package.json to detect framework for Vercel deployment."""
    pkg_path = workspace_path / "package.json"
    if not pkg_path.exists():
        return None
    try:
        raw_text = pkg_path.read_text(encoding="utf-8")
        pkg_data = json.loads(raw_text)
        if not isinstance(pkg_data, dict):
            return None
        deps = {**pkg_data.get("dependencies", {}), **pkg_data.get("devDependencies", {})}
        if "vite" in deps:
            return "vite"
        if "next" in deps:
            return "nextjs"
        if "nuxt" in deps:
            return "nuxtjs"
        if "@sveltejs/kit" in deps:
            return "sveltekit"
        if "svelte" in deps:
            return "svelte"
        if "astro" in deps or "@astrojs/core" in deps:
            return "astro"
        if "remix" in deps or "@remix-run/react" in deps:
            return "remix"
        if "react-scripts" in deps:
            return "create-react-app"
        if "vue" in deps:
            return "vue"
    except Exception as exc:
        logger.warning("Failed to parse package.json for framework detection: %s", exc)
    return None
