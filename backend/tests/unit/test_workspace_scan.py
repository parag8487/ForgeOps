# SPDX-License-Identifier: Apache-2.0
"""The backend's own workspace scan sees what the agent's does, and stores no secret it should not."""

from __future__ import annotations

from pathlib import Path

import pytest
from src.analysis.indexer import _inventory_document
from src.deployments.autonomous_source import scan_workspace_to_report
from src.secrets.redaction import create_redacted_prompt, redact_source

from tests import synthetic_secrets

GOOGLE_KEY = synthetic_secrets.google_key()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    def put(path: str, body: str | bytes) -> None:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body if isinstance(body, bytes) else body.encode())

    put(".github/workflows/ci.yml", "name: ci\non: push\n")
    put(".devcontainer/devcontainer.json", "{}")
    put(".env", "STRIPE_KEY=live-value\n")
    put(".env.production", "STRIPE_KEY=live-value\n")
    put(".env.example", "STRIPE_KEY=\n")
    put("certs/server.pem", "key material")
    put("app.py", f'KEY = "{GOOGLE_KEY}"\nURL = "postgresql://shop:' + 'hunter2hunter2@db:5432/shop"\n')
    put("logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00")
    put("weights/model.onnx", b"\x01" * 2_000_000)
    put("node_modules/x/index.js", "x")
    put(".pytest_cache/v", "x")
    put(".terraform/providers/x", "x")
    return tmp_path


def test_pipeline_definitions_in_dot_directories_are_seen(workspace: Path) -> None:
    paths = {f.path for f in scan_workspace_to_report(workspace).files}
    assert {".github/workflows/ci.yml", ".devcontainer/devcontainer.json", ".env.example"} <= paths
    assert not any(p.startswith(("node_modules/", ".pytest_cache/", ".terraform/")) for p in paths)


def test_a_secret_file_is_named_and_never_read(workspace: Path) -> None:
    report = scan_workspace_to_report(workspace)
    assert not {".env", ".env.production", "certs/server.pem"} & {f.path for f in report.files}
    assert "live-value" not in report.model_dump_json()
    reasons = {s.path: s.reason for s in report.inventory.skipped}
    assert "never read" in reasons[".env"]
    assert "never read" in reasons["certs/server.pem"]


def test_binary_and_oversized_files_are_reported_rather_than_dropped_or_garbled(workspace: Path) -> None:
    report = scan_workspace_to_report(workspace)
    skipped = {s.path: s for s in report.inventory.skipped}
    assert skipped["weights/model.onnx"].size_bytes == 2_000_000
    assert skipped["logo.png"].reason == "binary"
    assert "logo.png" not in {f.path for f in report.files}


def test_a_credential_in_source_is_redacted_and_counted_but_the_datastore_stays_visible(workspace: Path) -> None:
    app = next(f for f in scan_workspace_to_report(workspace).files if f.path == "app.py")
    assert GOOGLE_KEY not in app.content and "hunter2hunter2" not in app.content
    assert "postgresql://" in app.content and "@db:5432/shop" in app.content
    assert app.redaction_count == 2
    assert all(GOOGLE_KEY not in chunk.text for chunk in app.chunks)


def test_what_was_skipped_reaches_the_stored_inventory(workspace: Path) -> None:
    document = _inventory_document(scan_workspace_to_report(workspace).inventory)
    assert {"path": "weights/model.onnx", "size_bytes": 2_000_000, "reason": "larger than 1 MB"} in document["skipped"]


def test_ordinary_code_is_not_mistaken_for_a_secret() -> None:
    code = "headers = {'Authorization': `Bear" + "er ${token}`}\nurl = 'redis://localhost:6379/0'\nskip_this = 1\n"
    assert redact_source(code) == (code, 0)


def test_a_prompt_never_carries_a_provider_key_or_a_private_key() -> None:
    begin = synthetic_secrets.pem_header()
    key = f"{begin}\nMIIabc\n{begin.replace('BEGIN', 'END')}"
    prompt = str(create_redacted_prompt(f"{GOOGLE_KEY}\n{key}\nhello"))
    assert GOOGLE_KEY not in prompt and "MIIabc" not in prompt and "hello" in prompt


@pytest.mark.parametrize(
    "url",
    [
        "postgres://postgres:" + "postgres@localhost:5432/x",
        "mysql://root:" + "password@db/x",
        "amqp://guest:" + "guest@mq",
        "redis://:${REDIS_PASSWORD}@r",
    ],
)
def test_a_sample_password_is_not_a_secret(url: str) -> None:
    assert redact_source(url) == (url, 0)


def test_a_real_password_in_a_url_is_one() -> None:
    text, count = redact_source("postgres://shop:" + "x9Kq27hhT2pL@db.internal/shop")
    assert count == 1 and "x9Kq27hhT2pL" not in text and "db.internal/shop" in text
