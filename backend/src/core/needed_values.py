# SPDX-License-Identifier: Apache-2.0
"""Which values a delivery needs from the user, read from the files as they were written.

The plan names them before there is a file, so it can only guess. The files know: a database that is one of the services
has an address nobody has to type, and a password that is read from the environment has to come from somewhere.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Final

import yaml

from .aws_module import (
    GIVEN,
    GIVEN_IN_AWS,
    Block,
    blocks,
    files_of,
    goes_to_aws,
    image_variable,
    image_variables,
    made_parameters,
    platform_of,
    read_parameters,
)
from .plan_contract import CONTAINER_FILE, DeliveryStep, ImageBuild

#: The address of a database, a cache or a queue.
STORE_ADDRESS: Final = re.compile(
    r"^(?:.*_)?(?:MONGO(?:DB)?|DATABASE|DB|POSTGRES(?:QL)?|PG|MYSQL|MARIADB|REDIS|VALKEY|CELERY_BROKER|BROKER|AMQP|RABBITMQ|KAFKA|"
    r"ELASTIC(?:SEARCH)?)_?(?:URI|URL|DSN|HOST|ADDRESS|CONNECTION(?:_STRING)?|BROKERS|SERVERS)$",
    re.I,
)
#: The image of something that keeps data or passes work on.
_STORE_IMAGE: Final = re.compile(
    r"(?:^|/)(?:mongo|postgres|postgis|pgvector|timescaledb|mysql|mariadb|redis|valkey|rabbitmq|kafka|elasticsearch|opensearch)\b",
    re.I,
)


def addresses_nobody_has(services: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, str, list[str]]]:
    """Services that take the address of a store from outside although the same file starts one: service, name, stores."""
    stores = [name for name, one in services.items() if _STORE_IMAGE.search(str(one.get("image") or ""))]
    found = []
    for service, one in services.items() if stores else ():
        given = one.get("environment") or {}
        values = given.items() if isinstance(given, Mapping) else (str(v).partition("=")[::2] for v in given)
        for name, value in values:
            whole = _INTERPOLATED.fullmatch(str(value if value is not None else "").strip().strip("\"'"))
            if (whole and not whole["rest"] or value is None) and STORE_ADDRESS.match(str(name)):
                found.append((service, str(name), stores))
    return found


#: `$NAME`, `${NAME}` and `${NAME:-default}` as Compose reads them. `$$` is a dollar sign.
_INTERPOLATED = re.compile(r"\$(?:(?P<escaped>\$)|\{(?P<name>[A-Za-z_]\w*)(?P<rest>[^}]*)\}|(?P<plain>[A-Za-z_]\w*))")


def with_needed_values(steps: Sequence[DeliveryStep], bodies: Mapping[str, str]) -> list[DeliveryStep]:
    """The same steps, each asking for what its files have no value for. One whose files cannot be read is left alone.

    The files also say which processor the images of a module for AWS are for. It is rarely the one of the computer that
    builds them."""
    result = []
    for step in steps:
        step = with_its_images(step, bodies)
        look = _LOOK.get(step.kind)
        needed = look(step, bodies) if look is not None else None
        if needed is not None:
            planned = step.settings.environment
            step = _with(step, environment=[n for n in planned if n in needed] + sorted(needed - set(planned)))
        result.append(step)
    return result


def with_its_images(step: DeliveryStep, bodies: Mapping[str, str]) -> DeliveryStep:
    """The same step, building the images its module waits for."""
    return _with(step, images=_images(step, bodies))


def _with(step: DeliveryStep, **settings: Any) -> DeliveryStep:
    return step.model_copy(update={"settings": step.settings.model_copy(update=settings)})


def _images(step: DeliveryStep, bodies: Mapping[str, str]) -> list[ImageBuild]:
    """The images of a module for AWS, by the names it has for them and for the processor it runs them on."""
    images = step.settings.images
    if not goes_to_aws(step) or not (module := _module(step, bodies)):
        return images
    wanted = image_variables(module)
    missing = [variable for variable in wanted if variable not in {image_variable(i.name) for i in images}]
    if len(missing) == 1:
        # Whoever wrote the module called it something else than the plan, or the plan has forgotten it.
        name, unasked = missing[0].removeprefix("image_"), [i for i in images if image_variable(i.name) not in wanted]
        files = [path for path in bodies if CONTAINER_FILE.search(path)]
        if len(unasked) == 1:
            images = [i.model_copy(update={"name": name}) if i is unasked[0] else i for i in images]
        elif not images and len(files) == 1:
            images = [ImageBuild(name=name, dockerfile=files[0])]
    return [i if i.platform else i.model_copy(update={"platform": platform_of(module)}) for i in images]


def _documents(paths: Sequence[str], bodies: Mapping[str, str]) -> list[Any] | None:
    """Every YAML document of these files, or None when one of them is missing or is not YAML."""
    found: list[Any] = []
    for path in paths:
        if not path.lower().endswith((".yml", ".yaml")):
            continue
        if path not in bodies:
            return None
        try:
            found += list(yaml.safe_load_all(bodies[path]))
        except yaml.YAMLError:
            return None
    return found or None


def _nodes(node: Any) -> Iterator[Any]:
    yield node
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _nodes(child)


def _compose(step: DeliveryStep, bodies: Mapping[str, str]) -> set[str] | None:
    documents = _documents(step.files, bodies)
    if documents is None:
        return None
    names: set[str] = set()
    for text in (node for node in _nodes(documents) if isinstance(node, str)):
        for match in _INTERPOLATED.finditer(text):
            # Everything after the name but `?` is a way to do without a value.
            if not match["escaped"] and (match["rest"] or "").lstrip(":")[:1] in ("", "?"):
                names.add(match["name"] or match["plain"])
    for service in (s for d in documents if isinstance(d, dict) for s in _mapping(d.get("services")).values()):
        environment = _mapping(service).get("environment")
        if isinstance(environment, dict):
            names |= {str(name) for name, value in environment.items() if value is None}
        elif isinstance(environment, list):
            names |= {str(entry) for entry in environment if "=" not in str(entry)}
    return names


def _mapping(node: Any) -> dict[Any, Any]:
    return node if isinstance(node, dict) else {}


def _kubernetes(step: DeliveryStep, bodies: Mapping[str, str]) -> set[str] | None:
    secret, documents = step.settings.secret, _documents(step.files, bodies)
    if documents is None or secret is None:
        return None
    names: set[str] = set()
    for node in (n for n in _nodes(documents) if isinstance(n, dict)):
        if _mapping(node.get("secretRef")).get("name") == secret or node.get("secretName") == secret:
            return None  # it takes whatever is in there, so only the plan can say what that has to be
        reference = _mapping(node.get("secretKeyRef"))
        if reference.get("name") == secret and reference.get("key") and not reference.get("optional"):
            names.add(str(reference["key"]))
    return names


def _module(step: DeliveryStep, bodies: Mapping[str, str]) -> list[Block]:
    return [one for path, body in files_of(step, bodies).items() for one in blocks(path, body)]


def _opentofu(step: DeliveryStep, bodies: Mapping[str, str]) -> set[str] | None:
    module = _module(step, bodies)
    if not module:
        return None
    # ForgeOps knows these itself, and nobody is asked for them.
    given = GIVEN
    if goes_to_aws(step):
        given = GIVEN_IN_AWS | {*image_variables(module)}  # nobody can type the address of an image
    declared = {
        f"TF_VAR_{one.type}"
        for one in module
        if one.kind == "variable" and one.type not in given and one.value("default") is None
    }
    # What is not a variable of the module is for the tool itself, such as the credentials of a cloud account. In AWS it is
    # for the application, and what the module puts there itself is not asked for.
    others = {n for n in step.settings.environment if not n.startswith("TF_VAR_")}
    if goes_to_aws(step):
        others = (others | read_parameters(module)) - made_parameters(module)
    return declared | others


_LOOK: dict[str, Callable[[DeliveryStep, Mapping[str, str]], set[str] | None]] = {
    "compose": _compose,
    "kubernetes": _kubernetes,
    "opentofu": _opentofu,
}
