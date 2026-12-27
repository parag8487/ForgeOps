# SPDX-License-Identifier: Apache-2.0
"""What the engineer does when it is told to: only what is on the list, and nothing that costs or deletes without a button."""

from __future__ import annotations

import json
import random

import pytest
from src.engineer.acting import Ability, AsItIsWritten, actions_of, how_to_act, placeholder, visible_part

PROJECT = "11111111-1111-1111-1111-111111111111"
VALUES = Ability("store_placeholders", "x", ("ABLY_KEY", "SESSION_SECRET"), {"vault": "dev", "project_id": PROJECT})
RUNS = Ability(
    "take_down",
    "x",
    ("Site in live",),
    {"project_id": PROJECT, "rows": {"Site in live": {"id": "d1", "environment": "live"}}},
)
CAN = [Ability("open_page", "x", ("/vault",)), VALUES, RUNS, Ability("read_project", "x", (), {"project_id": PROJECT})]


def _said(*actions: object, text: str = "I am filling them in.") -> str:
    return f"{text}\n\n```do\n{json.dumps({'actions': actions})}\n```"


def test_dummy_values_are_filled_in_when_the_user_asked_for_them() -> None:
    [one] = actions_of(_said({"do": "store_placeholders", "asked": True}), CAN)
    assert one.ask is False and [c["body"]["key"] for c in one.calls] == ["ABLY_KEY", "SESSION_SECRET"]
    assert all(c["path"] == "/secrets" and c["body"]["environment"] == "dev" and c["body"]["value"] for c in one.calls)
    assert "ABLY_KEY, SESSION_SECRET are in the vault (dev)" in one.done
    [idea] = actions_of(_said({"do": "store_placeholders", "names": ["SESSION_SECRET"], "asked": False}), CAN)
    assert idea.ask is True and len(idea.calls) == 1, "its own idea is a button"


def test_nothing_that_is_not_on_the_list_is_done() -> None:
    for wrong in (
        {"do": "delete_everything", "asked": True},
        {"do": "open_page", "names": ["https://example.com"], "asked": True},
        {"do": "take_down", "names": ["Another one"], "asked": True},
        "take_down",
    ):
        assert actions_of(_said(wrong), CAN) == []
    # A value that is stored already is not on the list, so it cannot be overwritten.
    [one] = actions_of(_said({"do": "store_placeholders", "names": ["STRIPE_KEY", "ABLY_KEY"], "asked": True}), CAN)
    assert [c["body"]["key"] for c in one.calls] == ["ABLY_KEY"]
    assert actions_of("no block at all", CAN) == [] and actions_of("```do\nnot json\n```", CAN) == []


def test_what_deletes_is_always_a_button() -> None:
    [one] = actions_of(_said({"do": "take_down", "names": ["Site in live"], "asked": True}), CAN)
    assert one.ask is True
    assert one.calls[0]["path"] == f"/projects/{PROJECT}/deployments/d1/take-down"
    assert one.calls[0]["body"] == {"confirm": "live"}


def test_the_block_is_never_shown_however_the_answer_arrives() -> None:
    whole = _said({"do": "read_project", "asked": True}, text="Reading it again. Use `forgeops-agent run` later.")
    for seed in range(50):
        cut, at, written, shown = random.Random(seed), 0, AsItIsWritten(), ""
        while at < len(whole):
            size = cut.randint(1, 7)
            shown += written.feed(whole[at : at + size])
            at += size
        assert shown.rstrip() == visible_part(whole) == "Reading it again. Use `forgeops-agent run` later."
    code = "Run this:\n```powershell\nforgeops-agent run\n```\nThat is all."
    written = AsItIsWritten()
    assert "".join(written.feed(c) for c in code) == code, "an ordinary code block stays"


@pytest.mark.parametrize(
    ("name", "like"),
    [
        ("NEXT_PUBLIC_SITE_URL", "http://localhost:3000"),
        ("DATABASE_URL", "postgresql://"),
        ("GMAIL_APP_PASSWORD", "placeholder-gmail-app-password"),
        ("ABLY_KEY", "placeholder.placeholder:"),
        ("PORT", "3000"),
    ],
)
def test_a_placeholder_has_the_form_that_is_expected(name: str, like: str) -> None:
    assert placeholder(name).startswith(like)


def test_a_secret_nobody_hands_out_is_random_and_long() -> None:
    assert len(placeholder("SESSION_SECRET")) >= 32 and placeholder("SESSION_SECRET") != placeholder("SESSION_SECRET")


def test_the_engineer_is_told_what_it_can_do_and_never_a_value() -> None:
    told = how_to_act(CAN)
    assert '"ABLY_KEY", "SESSION_SECRET"' in told and "never send them to a page" in told
    assert PROJECT not in told
