# SPDX-License-Identifier: Apache-2.0
"""Which folder somebody speaks of, when its name has spaces and the sentence goes on behind it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from src.core.folders import folder_in, look, without_folder

SAID = (
    "in my pc in this folder C:\\Users\\me\\Downloads\\New folder deploy my project from github the repo is named portfollio i "
    "think so deploy it to Docker and Vercel"
)
DISK = {
    "c:", "c:/users", "c:/users/me", "c:/users/me/downloads", "c:/users/me/downloads/new folder", "c:/users/me/downloads/new",
    "c:/work", "c:/work/my shop", "c:/work/my shop/web and api", "d:/", "d:/to do",
}  # fmt: skip


def _disk(path: str) -> tuple[bool | None, str, tuple[str, ...]]:
    plain = path.replace("\\", "/").rstrip("/").casefold()
    near = ("C:\\Users\\me\\Downloads\\New folder",) if plain.endswith("/new foldr") else ()
    return plain in DISK, path, near


def _blind(path: str) -> tuple[bool | None, str, tuple[str, ...]]:
    return None, path, ()


@pytest.mark.parametrize(
    ("said", "path"),
    [
        (SAID, "C:\\Users\\me\\Downloads\\New folder"),
        ("put it into C:\\work\\my shop\\web and api then deploy it", "C:\\work\\my shop\\web and api"),
        ("clone it to D:\\to do and run it", "D:\\to do"),
        ('the folder is "C:\\work\\my shop", deploy it', "C:\\work\\my shop"),
        ("C:/work new project on vercel", "C:/work"),
        ("use C:\\work. Then deploy", "C:\\work"),
        ("C:\\\\work\\\\my shop please", "C:\\work\\my shop"),
        ("first C:\\work and no, take D:\\to do", "D:\\to do"),
    ],
)
def test_the_folder_that_is_really_there_is_meant(said: str, path: str) -> None:
    found = folder_in(said, seen=_disk)
    assert found is not None and found.there is True
    assert found.path.replace("\\\\", "\\") == path


def test_a_folder_that_is_not_there_is_said_and_not_made_up() -> None:
    slip = folder_in("in C:\\Users\\me\\Downloads\\New foldr deploy my shop", seen=_disk)
    assert slip is not None and slip.there is False
    assert slip.path == "C:\\Users\\me\\Downloads\\New foldr" and slip.alike == (
        "C:\\Users\\me\\Downloads\\New folder",
    )
    new = folder_in("make it in C:\\work\\brand new then deploy", seen=_disk)
    assert new is not None and (new.there, new.path) == (False, "C:\\work\\brand new")


@pytest.mark.parametrize(
    ("said", "known", "path"),
    [
        (SAID, [], "C:\\Users\\me\\Downloads\\New folder"),
        ("deploy D:\\big things shop on vercel", ["D:\\big things\\api"], "D:\\big things"),
        ("get it into /srv/my-apps and deploy", [], "/srv/my-apps"),
    ],
)
def test_without_a_look_at_the_disk_the_words_decide(said: str, known: list[str], path: str) -> None:
    found = folder_in(said, known, seen=_blind)
    assert found is not None and found.there is None and found.path == path


def test_a_sentence_without_a_folder_has_none() -> None:
    for said in ("deploy my shop to vercel", "the address is https://github.com/me/shop", "test and/or live", ""):
        assert folder_in(said, seen=_disk) is None, said


def test_what_stands_behind_the_folder_is_still_read() -> None:
    plain = without_folder(SAID)
    assert "the repo is named portfollio" in plain and "New folder" not in plain and "in my pc" in plain


def test_it_looks_at_the_real_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "New Folder" / "shop").mkdir(parents=True)
    there: Callable[[str], tuple[bool | None, str, tuple[str, ...]]] = look
    monkeypatch.setattr("src.core.folders.on_disk", lambda path: tmp_path)
    assert there("C:\\new folder\\SHOP") == (True, "C:\\New Folder\\shop", ())
    assert there("C:\\new foldr") == (False, "C:\\new foldr", ("C:\\New Folder",))
    assert there("C:\\new foldr\\shop") == (False, "C:\\new foldr\\shop", ("C:\\New Folder\\shop",)), (
        "a slip in the middle"
    )
    assert there("C:\\new foldr\\nothing") == (False, "C:\\new foldr\\nothing", ())
    found = folder_in("put it into c:\\new folder deploy it on vercel")
    assert found is not None and (found.path, found.there, found.is_empty) == ("C:\\New Folder", True, False)
    assert look("C:\\..\\secret")[0] is False
