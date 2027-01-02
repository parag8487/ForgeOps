# SPDX-License-Identifier: Apache-2.0
"""Let ForgeOps see the folders of this computer, and nothing that is private.

ForgeOps can tell somebody that a folder they name is not there, or that it is empty, only when it can look. The agent does the
reading and the writing, so the containers need no more than to look: the disk is shared with them for reading, and the folders in
which programs keep keys and sign-ins are covered with empty ones.

    python scripts/share-disk.py            this computer's disk
    python scripts/share-disk.py D:\\       another one, shared instead
    python scripts/share-disk.py --hide C:\\secret --hide C:\\old    these as well
    python scripts/share-disk.py --off      none at all, which is how ForgeOps is installed

It writes `docker-compose.disk.yml`, which belongs to this computer and is not in the repository. Run it again when a program that
keeps a sign-in was installed. Compose takes the file with `-f docker-compose.disk.yml`, and the setup takes it by itself.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

WRITTEN = Path(__file__).resolve().parents[1] / "docker-compose.disk.yml"
#: The services that look at a folder. The one the agents talk to does not.
SERVICES = ("backend", "worker")
#: Beside everything in a home folder whose name begins with a dot.
PRIVATE = ("AppData", "Library")


def homes(root: Path) -> list[Path]:
    """The home folders on a disk. A link to another one is not followed."""
    found = []
    for around in ("Users", "home"):
        try:
            found += [one for one in sorted((root / around).iterdir()) if one.is_dir() and not one.is_symlink()]
        except OSError:
            continue  # not on this disk, or nobody may look, and then a container may not either
    return found


def private_places(root: Path, hide: Sequence[str] = ()) -> tuple[list[str], list[str]]:
    """Folders and files to cover, as they are called below the disk."""
    folders = [Path(one).resolve().relative_to(root.resolve()).as_posix() for one in hide]
    files = []
    for home in homes(root):
        try:
            inside = sorted(home.iterdir())
        except OSError:
            continue
        for one in inside:
            if not (one.name.startswith(".") or one.name in PRIVATE):
                continue
            # What a link leads to may be anywhere, and Docker cannot cover it. It leads nowhere inside a container.
            if one.is_symlink():
                continue
            (folders if one.is_dir() else files).append(one.relative_to(root).as_posix())
    return folders, files


def overlay(root: Path, hide: Sequence[str] = ()) -> str:
    drive = root.drive[:1].lower() or "c"
    folders, files = private_places(root, hide)
    shared = [{"type": "bind", "source": str(root), "target": f"/{drive}", "read_only": True}]
    shared += [
        {"type": "tmpfs", "target": f"/{drive}/{one}", "read_only": True, "tmpfs": {"size": 4096}} for one in folders
    ]
    shared += [{"type": "bind", "source": "/dev/null", "target": f"/{drive}/{one}", "read_only": True} for one in files]
    # JSON is YAML, and quotes every name as it has to be.
    services = {name: {"volumes": shared} for name in SERVICES}
    return "# Written by scripts/share-disk.py for this computer. Run it again instead of changing it.\n" + json.dumps(
        {"services": services}, indent=2
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Let ForgeOps see the folders of this computer, and nothing private.")
    parser.add_argument(
        "disk", nargs="?", default=f"{os.environ.get('SystemDrive', 'C:')}\\" if os.name == "nt" else ""
    )
    parser.add_argument("--off", action="store_true", help="share nothing any more")
    parser.add_argument(
        "--hide", action="append", default=[], help="a folder to cover as well; may be given several times"
    )
    asked = parser.parse_args()
    if asked.off:
        WRITTEN.unlink(missing_ok=True)
        print("No disk is shared any more. Start ForgeOps again for it to count.")
        return 0
    root = Path(asked.disk)
    if not asked.disk or not root.is_dir() or not root.drive:
        print("Name the disk of a Windows computer, for example C:\\", file=sys.stderr)
        return 2
    if strange := [
        one for one in asked.hide if not Path(one).is_dir() or Path(one).drive.lower() != root.drive.lower()
    ]:
        print(f"Not a folder on {root}: {', '.join(strange)}", file=sys.stderr)
        return 2
    WRITTEN.write_text(overlay(root, asked.hide) + "\n", encoding="utf-8", newline="\n")
    folders, files = private_places(root, asked.hide)
    print(f"{root} is shared for reading. {len(folders)} private folders and {len(files)} private files are covered.")
    print("Start ForgeOps again for it to count.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
