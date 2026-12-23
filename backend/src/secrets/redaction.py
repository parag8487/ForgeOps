import re
from typing import NewType

RedactedChunk = NewType("RedactedChunk", str)
RedactedInstruction = NewType("RedactedInstruction", str)
RedactedPrompt = NewType("RedactedPrompt", str)


_MARKER = "FORGEOPS_REDACTED_PATTERN"

#: Credential shapes. Each is specific enough that ordinary code does not match: a bare word after `Bearer`, or a
#: connection string without a password, is information the reader needs and not a secret.
_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile("-----BE" + r"GIN [A-Z ]*PRIVATE" + r" KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE" + " KEY-----"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile("git" + r"hub_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"(?:AK|AS)IA[A-Z0-9]{16}"),
    re.compile("AI" + r"za[0-9A-Za-z\-_]{30,}"),
    re.compile(r"\bs" + r"k-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}"),
    re.compile(r"\bxai-[A-Za-z0-9]{20,}"),
    re.compile("xo" + r"x[baprs]-[0-9A-Za-z-]{10,}"),
    re.compile("ver" + r"cel_[A-Za-z0-9_]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{24,}=*"),
)
#: The password inside the address of a database or a queue. Only the password goes: which datastore a project uses, and
#: where, is what a deployment is decided from.
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.\-]*://([^\s:/@\"'`]+):)([^\s@/\"'`${}<>]{3,})(@)", re.IGNORECASE)
#: Passwords that are examples in every manual. Hiding them hides nothing and confuses whoever reads the file.
_SAMPLE_PASSWORDS = frozenset(
    {
        "postgres",
        "password",
        "passwd",
        "pass",
        "secret",
        "admin",
        "root",
        "user",
        "test",
        "example",
        "changeme",
        "guest",
        "dev",
        "local",
        "mysql",
        "redis",
    }
)


def _hide_password(match: re.Match[str]) -> str:
    user, password = match.group(2), match.group(3)
    if password.lower() in _SAMPLE_PASSWORDS or password == user:
        return match.group(0)
    return f"{match.group(1)}{_MARKER}{match.group(4)}"


def redact_source(text: str) -> tuple[str, int]:
    """`text` without the credentials in it, and how many were removed."""
    count = 0
    for pattern in _PATTERNS:
        text, removed = pattern.subn(_MARKER, text)
        count += removed
    hidden = _URL_PASSWORD.sub(_hide_password, text)
    return hidden, count + hidden.count(_MARKER) - text.count(_MARKER)


def _redact_text(text: str, project_secrets: list[str] | None = None) -> str:
    result = text
    for secret in project_secrets or ():
        if secret:
            result = result.replace(secret, "FORGEOPS_REDACTED_VALUE")
    return redact_source(result)[0]


def create_redacted_chunk(text: str, project_secrets: list[str] | None = None) -> RedactedChunk:
    return RedactedChunk(_redact_text(text, project_secrets))


def create_redacted_instruction(text: str, project_secrets: list[str] | None = None) -> RedactedInstruction:
    return RedactedInstruction(_redact_text(text, project_secrets))


def create_redacted_prompt(text: str, project_secrets: list[str] | None = None) -> RedactedPrompt:
    return RedactedPrompt(_redact_text(text, project_secrets))
