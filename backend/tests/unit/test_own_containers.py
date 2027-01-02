# SPDX-License-Identifier: Apache-2.0
"""What belongs to a project on a computer that holds many others."""

from __future__ import annotations

from typing import Any

import pytest
from src.hostops.own import only_its_own, stack_of_folder


def _deployed(there: bool = True, **report: Any) -> dict[str, Any]:
    return {"id": "d-1", "environment": "live", "report": report, "there": there}


@pytest.mark.parametrize(
    ("path", "stack"),
    [
        ("C:\\Users\\me\\New folder/Port.folio", "portfolio"),
        ("/srv/_shop", "shop"),
        ("/srv/My Shop/", "myshop"),
        ("", ""),
    ],
)
def test_the_stack_of_a_folder_is_named_as_compose_names_it(path: str, stack: str) -> None:
    assert stack_of_folder(path) == stack


def test_a_stack_is_known_by_its_name_and_not_by_that_of_its_containers() -> None:
    inventory = {
        "containers": [
            {
                "name": "shop-live-web-1",
                "compose_project": "shop-live",
                "compose_service": "web",
                "image": "shop-live-web",
            },
            {"name": "web", "image": "somebody/web"},
            {"name": "other-web-1", "compose_project": "other", "image": "other-web"},
            {"name": "shop-db-1", "compose_project": "shop", "image": "postgres:17"},
        ],
        "images": [{"repository": "shop-live-web"}, {"repository": "other-web"}, {"repository": "postgres"}],
        "networks": [{"name": "shop-live_default"}, {"name": "other_default"}],
    }
    own = only_its_own(inventory, [_deployed(stack="shop-live", workloads=[{"name": "web"}])], "shop")
    assert [(one["name"], bool(one["deployment"])) for one in own["containers"]] == [
        ("shop-live-web-1", True),
        # Started by hand in the folder of the project: it is its own, and there is nothing to take down for it.
        ("shop-db-1", False),
    ]
    assert [one["repository"] for one in own["images"]] == ["shop-live-web", "postgres"]
    assert [one["name"] for one in own["networks"]] == ["shop-live_default"]


def test_what_is_left_of_something_taken_down_is_still_shown() -> None:
    inventory = {"containers": [{"name": "shop-previous", "image": "forgeops/shop:1"}, {"name": "shop-api"}]}
    own = only_its_own(inventory, [_deployed(there=False, workloads=[{"name": "shop"}])], "")
    assert own["containers"] == [{"name": "shop-previous", "image": "forgeops/shop:1", "deployment": None}]


def test_a_project_that_was_never_deployed_has_nothing_there() -> None:
    inventory = {
        "containers": [{"name": "a", "image": "b"}],
        "images": [{"repository": "b"}],
        "volumes": [{"name": "v"}],
    }
    own = only_its_own(inventory, [], "")
    assert own["containers"] == own["images"] == own["volumes"] == []
