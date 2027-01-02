# SPDX-License-Identifier: Apache-2.0
"""The folder somebody speaks of.

"in this folder C:\\Users\\me\\New folder deploy my project": a name may have spaces, and nothing says where it ends and the
sentence goes on. The engineer once took all of it for the name. Where ForgeOps can see the computer's disk it looks there, and
the longest part that is a real folder is the folder. Where it cannot, the folders of their projects and the words that never
belong to a name decide.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Final

#: Where a folder begins: `C:\\`, or a path that begins at the root or at home.
BEGINS: Final = re.compile(r"(?<![\w])[A-Za-z]:[\\/]|(?<![\w.:/])~?/(?=[\w.-]+/[\w.-])")
_ENDS: Final = re.compile(r"[\n\"'`,;<>|*?]|\.(?=\s|$)|\s[-\u2013\u2014]\s|[()](?=\s|$)")
#: Words with which the sentence goes on. None of them stands in the middle of a folder's name without a real one to prove it.
_GOES_ON: Final = frozenset(
    "deploy deploying get fetch clone pull put take run build add create make use push send publish host open start launch set my "
    "our the a an this that there here it its is are was i we you please pls plz and then to on also with from fro for in into at "
    "where which so but or if named called repo repository github via using by as not no only se me mein mai pe par ka ki ke ko "
    "hai he karo kar kardo do".split()
)


@dataclass(frozen=True, slots=True)
class Folder:
    #: As it is written on the computer, or as it was said when nothing like it is there.
    path: str
    #: Exactly the words of the sentence that are the folder, so that the rest can be read without them.
    said: str
    #: True and False were looked up. None means that this computer's disk cannot be seen from here.
    there: bool | None
    #: Folders beside it whose names are alike, when it is not there.
    alike: tuple[str, ...] = ()
    is_empty: bool = False


def _plain(path: str) -> str:
    return re.sub(r"[\\/]+", "/", path.strip()).rstrip("/").casefold()


def on_disk(path: str) -> Path | None:
    """Where a folder of the computer lies for this process. None when its disk cannot be seen from here."""
    drive = re.match(r"([A-Za-z]):[\\/]*(.*)", path.strip(), re.S)
    if drive is None:
        # A path of Linux or macOS looks the same on every computer, so nothing says that it is this one's: the agent may be on
        # another. Only a disk of Windows is shared on purpose (`scripts/share-disk.py`).
        return None
    if os.name == "nt":
        return Path(f"{drive[1]}:/")
    root = Path(f"/{drive[1].lower()}")
    # An empty mount, or one of another folder, is not the drive: nothing may be called missing because of it.
    return root if any((root / one).is_dir() for one in ("Users", "Windows", "Program Files")) else None


def look(path: str) -> tuple[bool | None, str, tuple[str, ...]]:
    """Whether a folder is there, how it is really written, and what is called alike beside it."""
    try:
        root = on_disk(path)
        if root is None:
            return None, path, ()
        drive = re.match(r"([A-Za-z]:)", path.strip())
        parts = [one for one in re.split(r"[\\/]+", path.strip()[2:] if drive else "") if one]
        if ".." in parts:
            return False, path, ()
        here, written = root, [drive[1].upper() if drive else str(root)]
        for at, part in enumerate(parts):
            names = [one.name for one in os.scandir(here) if one.is_dir()]
            # Windows does not care about capitals, and a disk seen from Linux does.
            real = next((n for n in names if n == part), None) or next(
                (n for n in names if n.casefold() == part.casefold()), None
            )
            if real is None:
                near = get_close_matches(part.casefold(), [n.casefold() for n in names], n=3, cutoff=0.7)
                beside = "\\".join(written) if drive else "/".join(written)
                alike = [f"{beside}\\{n}" for c in near for n in names if n.casefold() == c] if drive else []
                if rest := parts[at + 1 :]:
                    # A slip in the middle of a path: what is alike counts when the rest of it is there as well.
                    found = [look("\\".join([one, *rest])) for one in alike]
                    alike = [as_written for is_there, as_written, _ in found if is_there]
                return False, path, tuple(alike)
            here, written = here / real, [*written, real]
        return here.is_dir(), ("\\".join(written) if drive else str(here)), ()
    except OSError:
        return None, path, ()  # not allowed to look, which says nothing about whether it is there


#: Folders of the system. Nothing of anybody's own work is in them, and a change there can stop the computer.
_OF_WINDOWS: Final = frozenset(
    "windows|program files|program files (x86)|programdata|recovery|perflogs|system volume information|$recycle.bin".split(
        "|"
    )
)
_OF_UNIX: Final = frozenset("bin boot dev etc lib lib64 proc run sbin sys usr".split())
#: Folders in which programs keep keys and sign-ins.
_OF_KEYS: Final = frozenset(".ssh .aws .azure .gnupg .kube .docker .password-store".split())


def unfit(path: str, *, only_around_it: bool = False) -> str:
    """Why a folder cannot be a project, or nothing when it can.

    ForgeOps reads a project's folder, writes into it and sends parts of it to the model, so a whole disk, the system and the
    places of keys are never one. `only_around_it` is for the folder a repository is put into: that may be the home folder.
    """
    said = path.strip()
    drive = re.match(r"[A-Za-z]:", said)
    whole = ntpath.normpath(said) if drive else posixpath.normpath(said)
    parts = [one.casefold() for one in re.split(r"[\\/]+", whole[2:] if drive else whole) if one and one != "."]
    if any(one in _OF_KEYS for one in parts):
        return f"{said} is where keys and sign-ins are kept, so it cannot be a project."
    if parts and parts[0] in (_OF_WINDOWS if drive else _OF_UNIX if whole.startswith("/") else ()):
        return f"{said} belongs to the system of this computer, so it cannot be a project."
    # Programs keep their sign-ins in AppData. Only its folder for passing files is anybody's.
    if drive and "appdata" in parts and parts[parts.index("appdata") + 1 :][:2] != ["local", "temp"]:
        return f"{said} is where programs keep their own files, so it cannot be a project."
    if only_around_it:
        return ""
    if not parts:
        return f"{said} is a whole disk. Choose the folder of one project." if drive or whole.startswith("/") else ""
    if parts == ["root"] or (len(parts) <= 2 and parts[0] in ("users", "home")):
        return f"{said} holds everything of a person, not one project. Choose the folder of the project in it."
    return ""


def _is_empty(path: str) -> bool:
    try:
        root = on_disk(path)
        if root is None:
            return False
        inside = root.joinpath(*[one for one in re.split(r"[\\/]+", path.strip()[2:]) if one])
        return not any(os.scandir(inside))
    except OSError:
        return False


def holds_something(path: str) -> bool:
    """True only when it was looked at and something was found."""
    return look(path)[0] is True and not _is_empty(path)


def _as_spoken(rest: str) -> str:
    """The folder by its words alone: up to where the sentence goes on."""
    words = re.split(r"(\s+)", rest)
    # A backslash further on belongs to it, whatever words are before it: `C:\\work\\my shop\\web`.
    slash = max((at for at, word in enumerate(words) if re.search(r"[\\/]", word) and "://" not in word), default=0)
    taken = words[: slash + 1]
    for at in range(slash + 1, len(words), 2):
        word = words[at + 1] if at + 1 < len(words) else ""
        if not word or word.casefold().strip(".:!") in _GOES_ON:
            break
        taken += words[at : at + 2]
    return "".join(taken).strip().rstrip(".:!")


def folder_in(
    sentence: str, known: Sequence[str] = (), *, seen: Callable[[str], tuple[bool | None, str, tuple[str, ...]]] = look
) -> Folder | None:
    """The folder a sentence names, the last one when it names several. `known` are the folders of their projects."""
    begins = list(BEGINS.finditer(sentence))
    if not begins:
        return None
    # A folder in a folder is one path: only a new beginning is another one.
    start = begins[-1].start()
    before = sentence[start - 1] if start else ""
    rest = sentence[start:]
    if before and before in "\"'`" and before in rest:
        rest, quoted = rest[: rest.index(before)], True
    else:
        end = _ENDS.search(rest, 3)
        rest, quoted = (rest[: end.start()] if end else rest), False
    rest = rest.rstrip()
    spoken = rest if quoted else _as_spoken(rest)
    cuts = [] if quoted else [rest[: gap.start()] for gap in re.finditer(r"\s+", rest)]
    tries = sorted({rest, *cuts}, key=len, reverse=True)[:40]
    blind = False
    real = []
    for one in tries:
        is_there, written, _ = seen(re.sub(r"[\\/]+", lambda found: found[0][0], one))
        blind = blind or is_there is None
        # The beginning of a path is there in every sentence, `C:\\Users` for one, and is not what was meant.
        if is_there and len(_plain(one)) >= len(_plain(_first_word(spoken))):
            real.append(Folder(written, one, True, is_empty=_is_empty(written)))
    if real and len(_plain(real[0].said)) >= len(_plain(spoken)):
        return real[0]
    if blind:
        beside = {_plain(one) for path in known for one in (path, re.sub(r"[\\/][^\\/]+$", "", path))}
        for one in tries:
            if _plain(one) in beside:
                return Folder(one, one, None)
        return Folder(spoken, spoken, None)
    _, _, alike = seen(spoken)
    # "New foldr" is a slip for "New folder", also when there is a folder "New". Without one like it, the shorter is meant.
    return real[0] if real and not alike else Folder(spoken, spoken, False, alike)


def _first_word(path: str) -> str:
    """`C:\\\\a\\\\New` of `C:\\\\a\\\\New folder`: as far as it goes without any doubt."""
    last = max(path.rfind("\\"), path.rfind("/"))
    return path[: last + 1] + path[last + 1 :].split()[0] if path[last + 1 :].split() else path


def without_folder(sentence: str) -> str:
    """The sentence without the folder in it, whose words are no name of a project and no wish."""
    plain = sentence
    for begin in reversed(list(BEGINS.finditer(sentence))):
        rest = re.split(_ENDS, sentence[begin.start() :], maxsplit=1)[0]
        said = _as_spoken(rest)
        plain = f"{plain[: begin.start()]} {plain[begin.start() + len(said) :]}"
    return plain


__all__ = ["BEGINS", "Folder", "folder_in", "holds_something", "look", "without_folder"]
