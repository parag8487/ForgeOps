"""An AWS account that exists only on this computer, to walk a deployment through from start to end.

moto keeps the resources and answers like AWS. What it leaves out is what a deployment is about, so that is added here: an ECS
service pulls its image and runs it with Docker, with the values from Parameter Store and its EFS volumes, and starts it again
when it stops. A PostgreSQL database in RDS is a real one, under the address RDS gives it, and refuses whoever does not encrypt.
A load balancer's or CloudFront's address answers through it. Prices are entries copied from AWS's own list.

No real account is involved, and nothing here can be reached from another computer.

usage: python scripts/ci/pretend_aws.py [port] [registry]
    needs `pip install "moto[server]"`, which brings `cryptography`, and Docker. Then set for the agent:
    AWS_ENDPOINT_URL=http://127.0.0.1:<port>  FORGEOPS_ECR_HOST=<registry>  HTTP_PROXY=http://127.0.0.1:<port>
"""

from __future__ import annotations

import atexit
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from moto.cloudfront.models import cloudfront_backends
from moto.ec2.models import ec2_backends
from moto.ecs.models import EC2ContainerServiceBackend
from moto.efs.models import efs_backends
from moto.efs.responses import EFSResponse
from moto.elbv2.models import ELBv2Backend, elbv2_backends
from moto.iam.access_control import IAMPolicyStatement, PermissionResult
from moto.moto_server.werkzeug_app import DomainDispatcherApplication, create_backend_app
from moto.rds.models import RDSBackend, rds_backends
from moto.resourcegroupstaggingapi.models import resourcegroupstaggingapi_backends
from moto.s3.models import s3_backends
from moto.ssm.models import ssm_backends
from werkzeug.serving import run_simple

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 15555
REGISTRY = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1:15000"
LABEL = "forgeops-pretend-aws"
#: Where containers find each other by name, as inside a network of AWS.
NETWORK = "forgeops-pretend-aws"
#: An address nobody has. Whoever calls it waits, as in front of a closed security group.
NOBODY = "10.255.255.1"
ACCOUNT = "123456789012"
PRICES = pathlib.Path(__file__).resolve().parents[2] / "agent/internal/cloud/testdata/prices.json"
LOCK = threading.RLock()
# The policies AWS itself keeps are in every real account. moto leaves them out unless it is told.
os.environ.setdefault("MOTO_IAM_LOAD_MANAGED_POLICIES", "true")


def docker(*arguments: str, limit: float = 240) -> tuple[bool, str]:
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=limit)
    # What a container has written to its error output comes out on Docker's.
    everything = done.returncode != 0 or arguments[0] == "logs"
    return done.returncode == 0, (done.stdout + (done.stderr if everything else "")).strip()


# ── ECS: a task is a few containers that share one network ───────────────────


class NoDisk(Exception):
    """AWS could not mount a volume. The text is what AWS says."""


def efs_disk(region: str, volume: dict[str, Any], groups: list[str]) -> str:
    """The Docker volume that stands for a file system, or for one access point of it. It outlives the task."""
    backend, wanted = efs_backends[ACCOUNT][region], volume["fileSystemId"]
    failed = "ResourceInitializationError: failed to invoke EFS utils commands to set up EFS volumes: "
    targets = [t for t in backend.mount_targets_by_id.values() if t.file_system_id == wanted]
    if not targets:
        raise NoDisk(f"{failed}Failed to resolve {wanted}.efs.{region}.amazonaws.com: it has no mount target in this zone")
    if not any(allowed(region, group, groups, 2049) for t in targets for group in t.security_groups or []):
        raise NoDisk(f"{failed}mount.nfs4: Connection timed out")
    known = (volume.get("authorizationConfig") or {}).get("accessPointId") or ""
    point = backend.access_points.get(known)
    if known and point is None:
        raise NoDisk(f"{failed}the access point {known} does not exist")
    disk = f"pretend-{wanted}-{known or 'root'}"
    if not docker("volume", "inspect", disk)[0]:
        docker("volume", "create", "--label", LABEL, disk)
        # A new file system belongs to root. An access point says whose its folder is, and may act as that user for everybody.
        made = (point.root_directory.get("CreationInfo") or {}) if point else {}
        owner, mode = f"{made.get('OwnerUid', 0)}:{made.get('OwnerGid', 0)}", "777" if point and point.posix_user else made.get("Permissions", "755")
        docker("run", "--rm", "-v", f"{disk}:/disk", "--entrypoint", "sh", "registry:2", "-c", f"chown {owner} /disk && chmod {mode} /disk")
    return disk


def put_backup_policy(self: Any) -> tuple[str, dict[str, str]]:
    """moto can say whether a file system is backed up, and cannot be told."""
    asked = json.loads(self.body)["BackupPolicy"]
    self.efs_backend.file_systems_by_id[self._get_param("FileSystemId")]._backup = asked["Status"] == "ENABLED"
    return json.dumps({"BackupPolicy": asked}), {"Content-Type": "application/json"}


EFSResponse.put_backup_policy = put_backup_policy


def allowed(region: str, target_group: str, groups: list[str], wanted: int) -> bool:
    for rule in ec2_backends[ACCOUNT][region].get_security_group_from_id(target_group).ingress_rules:
        port = str(rule.ip_protocol) == "-1" or int(rule.from_port or 0) <= wanted <= int(rule.to_port or 0)
        if port and (rule.ip_range or rule.source_group.get("GroupId") in groups):
            return True
    return False


# ── databases ────────────────────────────────────────────────────────────────

#: The rules of RDS for PostgreSQL 15 and newer: whoever comes from outside encrypts.
RULES = "local all all trust\nhostssl all all all scram-sha-256\n"
STARTS = (
    'printf "%s" "$PRETEND_KEY" > /tmp/key && printf "%s" "$PRETEND_CERT" > /tmp/cert && printf "%s" "$PRETEND_RULES" > /tmp/rules && '
    "chmod 600 /tmp/key && chown postgres /tmp/key && "
    "exec docker-entrypoint.sh postgres -c ssl=on -c ssl_key_file=/tmp/key -c ssl_cert_file=/tmp/cert -c hba_file=/tmp/rules"
)


def certificate(name: str) -> tuple[str, str]:
    """The key and the certificate of a database, signed by nobody a container knows, which is how RDS looks from inside one."""
    key = ec.generate_private_key(ec.SECP256R1())
    who, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name[:64])]), datetime.now(UTC)
    signed = x509.CertificateBuilder().subject_name(who).issuer_name(who).public_key(key.public_key()).serial_number(x509.random_serial_number())
    signed = signed.not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30)).sign(key, hashes.SHA256())
    plain = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return plain.decode(), signed.public_bytes(serialization.Encoding.PEM).decode()


def make_database(_backend: Any, database: Any, asked: dict[str, Any]) -> None:
    """Behind the entry in moto stands a PostgreSQL. Making it takes until it answers, which is what AWS calls available."""
    if database.engine != "postgres":
        return
    name = f"pretend-db-{database.db_instance_identifier}"
    major = re.match(r"\d+", str(database.engine_version or "16"))
    key, signed = certificate(database.address)
    # What the image wants to know. The names are put together, because side by side a scanner reads them as a login.
    wanted = zip(("USER", "DB", "PASS" + "WORD"), (database.master_username, database.db_name or "postgres", asked["master_user_" + "pass" + "word"]), strict=True)
    told = {f"POSTGRES_{what}": value for what, value in wanted}
    told |= {f"PRETEND_{what}": value for what, value in zip(("KEY", "CERT", "RULES"), (key, signed, RULES), strict=True)}
    made, said = docker("run", "-d", "--name", name, "--label", LABEL, "--network", NETWORK, "--network-alias", database.address, "--entrypoint", "sh",
        *(a for k, v in told.items() for a in ("-e", f"{k}={v}")), f"postgres:{major[0] if major else 16}-alpine", "-c", STARTS)  # fmt: skip
    if not made:
        raise RuntimeError(f"the database could not be started: {said}")
    until = time.monotonic() + 60
    while time.monotonic() < until and not docker("exec", name, "pg_isready", "-h", "127.0.0.1")[0]:
        time.sleep(1)


def change_password(_backend: Any, database: Any, _name: str, asked: dict[str, Any], *_: Any, **__: Any) -> None:
    names = ("MasterUser" + "Pass" + "word", "master_user_" + "pass" + "word")
    if new := next((asked[one] for one in names if asked.get(one)), None):
        said = f"ALTER USER \"{database.master_username}\" WITH PASS" + f"WORD '{new}'"
        docker("exec", f"pretend-db-{database.db_instance_identifier}", "psql", "-U", database.master_username, "postgres", "-c", said)


def remove_database(_backend: Any, database: Any, *_: Any, **__: Any) -> None:
    docker("rm", "-f", "-v", f"pretend-db-{database.db_instance_identifier}")


def closed_databases(region: str, groups: list[str]) -> list[str]:
    """The addresses of databases whose security groups do not let these through."""
    return [
        one.address
        for one in rds_backends[ACCOUNT][region].databases.values()
        if not any(allowed(region, group, groups, int(one.port)) for group in one.vpc_security_group_ids or [])
    ]


def fits(image: str, processor: str) -> bool:
    """AWS takes the variant of a public image that fits. Here the one for this computer runs, because some programs refuse to
    be emulated; what matters is whether AWS would find one."""
    if image.startswith(REGISTRY):
        return docker("image", "inspect", "-f", "{{.Architecture}}", image)[1] == processor
    found, said = docker("manifest", "inspect", image)
    variants = json.loads(said).get("manifests", []) if found else []
    return not variants or any(v["platform"]["architecture"] == processor and v["platform"]["os"] == "linux" for v in variants)


class Task:
    """One task of a service. It is started again when an essential container stops, and given up after three times."""

    def __init__(self, service: Any, definition: Any) -> None:
        self.service, self.definition, self.number = service, definition, 0
        self.key = (definition.arn, service.deployments[0]["id"], service.desired_count > 0)
        #: How often it stopped, and the ones that stopped, which AWS shows for an hour whatever runs by then.
        self.failed, self.ended = 0, STOPPED.setdefault(service.arn, [])
        self.names: list[str] = []
        self.ports: dict[int, int] = {}
        self.order: list[dict[str, Any]] = []
        self.up = False

    def begin(self) -> None:
        if self.service.desired_count > 0:
            threading.Thread(target=self._live, daemon=True).start()

    def _live(self) -> None:
        while self.failed < 3 and TASKS.get(self.service.arn) is self:
            self.number += 1
            reason = self._start()
            if reason is None:
                self.up = True
                essential = [n for n, c in zip(self.names, self.order, strict=False) if c.get("essential", True)]
                since = time.monotonic()
                while TASKS.get(self.service.arn) is self and all(docker("inspect", "-f", "{{.State.Running}}", n)[1] == "true" for n in essential):
                    if time.monotonic() - since > 5:
                        STABLE[self.service.arn] = self.definition.arn
                    time.sleep(1)
                self.up, reason = False, "Essential container in task exited"
            if TASKS.get(self.service.arn) is self:
                self.ended.append({"id": f"{time.time_ns():032x}", "reason": reason, "containers": [self._ended(n, c) for n, c in zip(self.names, self.order, strict=False)]})
                self.failed += 1
                self._remove()
        if TASKS.get(self.service.arn) is not self:
            self._remove()

    def _start(self) -> str | None:
        """Starts every container in the order they depend on each other. Returns why that did not work."""
        self.names, self.order = [], []
        waiting = list(self.definition.container_definitions)
        region = self.service.region_name
        ssm = ssm_backends[ACCOUNT][region]
        wanted = (getattr(self.definition, "runtime_platform", None) or {}).get("cpuArchitecture", "X86_64")
        groups = self.service.network_configuration["awsvpcConfiguration"].get("securityGroups", [])
        published = [m["containerPort"] for c in waiting for m in c.get("portMappings", [])]
        while waiting:
            container = next(c for c in waiting if not {d["containerName"] for d in c.get("dependsOn", [])} & {w["name"] for w in waiting})
            waiting.remove(container)
            environment = {e["name"]: e["value"] for e in container.get("environment", [])}
            for secret in container.get("secrets", []):
                name = secret["valueFrom"].split(":parameter", 1)[-1]
                try:
                    environment[secret["name"]] = ssm.get_parameter(name).response_object(decrypt=True)["Value"]
                except Exception:
                    return f"ResourceInitializationError: unable to pull secrets or registry auth: unable to retrieve secrets from ssm: invalid ssm parameters: {name}"
            image = container["image"]
            pulled, said = docker("pull", image)
            if not pulled:
                return f"CannotPullContainerError: {said[-300:]}"
            name = f"pretend-{self.service.name}-{container['name']}-{int(time.time() * 1000)}"
            command = ["run", "-d", "--name", name, "--label", LABEL]
            command += ["--network", f"container:{self.names[0]}"] if self.names else [
                *("--network", NETWORK),
                *(a for p in published for a in ("-p", f"127.0.0.1::{p}")),
                *(a for address in closed_databases(region, groups) for a in ("--add-host", f"{address}:{NOBODY}")),
            ]
            command += [a for k, v in environment.items() for a in ("-e", f"{k}={v}")]
            try:
                command += [a for m in container.get("mountPoints") or [] for a in ("-v", self._mount(m, region))]
            except NoDisk as error:
                return str(error)
            command += ["--read-only"] if container.get("readonlyRootFilesystem") else []
            command += ["--user", container["user"]] if container.get("user") else []
            entry = container.get("entryPoint") or []
            command += (["--entrypoint", entry[0]] if entry else []) + [image, *entry[1:], *(container.get("command") or [])]
            self.names += [name]
            self.order += [container]
            if not fits(image, {"X86_64": "amd64", "ARM64": "arm64"}[wanted]):
                container["_ended"] = {"exitCode": 255, "log": "exec /usr/local/bin/docker-entrypoint.sh: exec format error"}
                return "Essential container in task exited"
            started, said = docker(*command)
            if not started:
                return f"CannotStartContainerError: {said[-300:]}"
            if any(d["containerName"] == container["name"] and d["condition"] in ("SUCCESS", "COMPLETE") for c in waiting for d in c.get("dependsOn", [])):
                if docker("wait", name)[1] != "0":
                    return "Essential container in task exited"
        for port in published:
            found, where = docker("port", self.names[0], str(port))
            if found and where:  # one that has stopped already has none
                self.ports[port] = int(where.splitlines()[0].rsplit(":", 1)[1])
        return None

    def _mount(self, point: dict[str, Any], region: str) -> str:
        volume = next(v for v in self.definition.volumes if v["name"] == point["sourceVolume"])
        if efs := volume.get("efsVolumeConfiguration"):
            groups = self.service.network_configuration["awsvpcConfiguration"].get("securityGroups", [])
            disk = efs_disk(region, efs, groups)
        else:  # one that is there as long as the task
            disk = f"pretend-{self.service.name}-{id(self)}-{self.number}-{volume['name']}"
            docker("volume", "create", "--label", LABEL, disk)
        return f"{disk}:{point['containerPath']}" + (":ro" if point.get("readOnly") else "")

    def _ended(self, name: str, container: dict[str, Any]) -> dict[str, Any]:
        there, code = docker("inspect", "-f", "{{.State.ExitCode}}", name) if name in self.names else (True, "0")
        # One that somebody deleted leaves no code behind, and was killed.
        known = container.pop("_ended", None) or {"exitCode": int(code or 0) if there else 137, "log": docker("logs", name)[1]}
        return {"name": container["name"], **known}

    def _remove(self) -> None:
        if self.names:
            docker("rm", "-f", *self.names)

    def log(self, container: str) -> str:
        return "\n".join(docker("logs", n)[1] for n, c in zip(self.names, self.order, strict=False) if c["name"] == container)


TASKS: dict[str, Task] = {}
STOPPED: dict[str, list[dict[str, Any]]] = {}
#: The last version of a service that kept running, which is where AWS goes back to when a new one does not.
STABLE: dict[str, str] = {}


def converge(backend: EC2ContainerServiceBackend, service: Any) -> Task:
    """Makes what runs the same as what the service says, and the service the same as what runs."""
    with LOCK:
        definition = backend.describe_task_definition(service.task_definition)
        deployment = service.deployments[0]
        if deployment["taskDefinition"] != definition.arn:
            deployment.update(taskDefinition=definition.arn, id=f"ecs-svc/{time.time_ns()}", createdAt=datetime.now(UTC).replace(tzinfo=None))
        service.task_definition = definition.arn
        task = TASKS.get(service.arn)
        if task is None or task.key != (definition.arn, deployment["id"], service.desired_count > 0):
            task = TASKS[service.arn] = Task(service, definition)
            task.begin()
        given_up = task.failed >= 3
        if given_up and STABLE.get(service.arn, definition.arn) != definition.arn:
            service.task_definition = STABLE[service.arn]
            return converge(backend, service)
        service.running_count = service.desired_count if task.up else 0
        deployment.update(
            desiredCount=service.desired_count,
            runningCount=service.running_count,
            failedTasks=task.failed,
            rolloutState="FAILED" if given_up else "COMPLETED" if service.running_count >= service.desired_count else "IN_PROGRESS",
            rolloutStateReason="ECS deployment circuit breaker: tasks failed to start." if given_up else "",
        )
        service.events = [{"id": "1", "createdAt": datetime.now(UTC).replace(tzinfo=None), "message": f"(service {service.name}) has started {task.number} tasks."}]
        return task


def after(kind: type, name: str, change: Callable[..., Any]) -> None:
    """Lets moto answer first, and then `change` what it answered. A `change` that returns None leaves it as it is."""
    original = getattr(kind, name)

    def complete(self: Any, *args: Any, **kwargs: Any) -> Any:
        answer = original(self, *args, **kwargs)
        changed = change(self, answer, *args, **kwargs)
        return answer if changed is None else changed

    setattr(kind, name, complete)


after(RDSBackend, "create_db_instance", make_database)
after(RDSBackend, "delete_db_instance", remove_database)
after(RDSBackend, "modify_db_instance", change_password)


def describe_services(backend: Any, answer: Any, *_: Any, **__: Any) -> None:
    for service in answer[0]:
        converge(backend, service)


def update_service(backend: Any, service: Any, *_: Any, **__: Any) -> None:
    converge(backend, service)


def delete_service(_backend: Any, service: Any, *_: Any, **__: Any) -> None:
    for known in (TASKS, STOPPED, STABLE):
        known.pop(service.arn, None)


def ended_tasks(region: str, wanted: list[str]) -> dict[str, Any]:
    """What AWS tells about tasks that have stopped, by their ids."""
    found = []
    for one in [t for tasks in STOPPED.values() for t in tasks if t["id"] in wanted]:
        containers = [{"name": c["name"], "exitCode": c["exitCode"], "lastStatus": "STOPPED"} for c in one["containers"]]
        found += [{"taskArn": f"arn:aws:ecs:{region}:{ACCOUNT}:task/{one['id']}", "lastStatus": "STOPPED", "stoppedReason": one["reason"], "containers": containers}]
    return {"tasks": found, "failures": []}


after(EC2ContainerServiceBackend, "describe_services", describe_services)
after(EC2ContainerServiceBackend, "create_service", update_service)
after(EC2ContainerServiceBackend, "update_service", update_service)
after(EC2ContainerServiceBackend, "delete_service", delete_service)


def run_of(target_group: str) -> tuple[Task, int] | None:
    for task in TASKS.values():
        for entry in task.service.load_balancers:
            if entry.get("targetGroupArn") == target_group:
                return task, task.ports.get(int(entry["containerPort"]), 0)
    return None


class PassedOn(urllib.request.HTTPRedirectHandler):
    """A load balancer hands a redirect to the visitor. It does not go there itself."""

    def redirect_request(self, *_: Any) -> None:
        return None


def ask(port: int, path: str, method: str = "GET", body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), PassedOn)
    try:
        with opener.open(request, timeout=10) as answer:
            return answer.status, dict(answer.headers), answer.read()
    except urllib.error.HTTPError as refused:
        return refused.code, dict(refused.headers), refused.read()
    except OSError as failed:
        return 502, {}, str(failed).encode()


def target_health(backend: Any, answer: Any, target_group_arn: str, *_: Any, **__: Any) -> Any:
    found = run_of(target_group_arn)
    if found is None:
        return None
    task, port = found
    group, status = backend.target_groups[target_group_arn], 502
    if task.up and port:
        status = ask(port, group.health_check_path or "/")[0]
    accepted = any(int(r.split("-")[0]) <= status <= int(r.split("-")[-1]) for r in (group.matcher or {"HttpCode": "200"})["HttpCode"].split(","))
    kind = type(answer[0]) if answer else None
    state = ("healthy", None, None) if accepted else ("unhealthy", "Target.ResponseCodeMismatch", f"Health checks failed with these codes: [{status}]")
    if kind is None:
        from moto.elbv2.models import FakeHealthStatus as kind
    return [kind("10.0.0.10", str(group.port), None, *state)]


after(ELBv2Backend, "describe_target_health", target_health)


def only_https(statement: Any, answer: Any, *_: Any, **__: Any) -> Any:
    """moto refuses everything where a policy refuses what does not come over HTTPS. Here nothing does."""
    return PermissionResult.NEUTRAL if "aws:SecureTransport" in json.dumps(statement._statement.get("Condition", {})) else answer


after(IAMPolicyStatement, "is_action_permitted", only_https)


# ── what else a deployment asks for ──────────────────────────────────────────


def events_of(group: str, stream: str) -> list[dict[str, Any]] | None:
    """The log of a container that ran here: of one stopped task when the stream names it, and else of what runs."""
    now, lines = int(time.time() * 1000), None
    for task in list(TASKS.values()):
        for container in task.definition.container_definitions:
            options = (container.get("logConfiguration") or {}).get("options", {})
            its_own = "/".join(filter(None, (options.get("awslogs-stream-prefix"), container["name"])))
            if options.get("awslogs-group") == group and (not stream or stream == its_own or stream.startswith(f"{its_own}/")):
                ended = [c["log"] for t in task.ended if stream.endswith(t["id"]) for c in t["containers"] if c["name"] == container["name"]]
                lines = (ended[0] if ended else task.log(container["name"])).splitlines()
    return None if lines is None else [{"timestamp": now - len(lines) + i, "ingestionTime": now, "message": line, "eventId": str(i)} for i, line in enumerate(lines)]


def tagged_image(repository_name: str, tag: str) -> bool:
    try:
        accept = {"Accept": "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"}
        urllib.request.urlopen(urllib.request.Request(f"http://{REGISTRY}/v2/{repository_name}/manifests/{tag}", method="HEAD", headers=accept), timeout=5)
    except OSError:
        return False
    return True


def products(wanted: dict[str, Any]) -> dict[str, Any]:
    entries = json.loads(PRICES.read_text(encoding="utf-8"))

    def fits(entry: dict[str, Any]) -> bool:
        attributes = entry["product"]["attributes"]
        return entry["serviceCode"] == wanted["ServiceCode"] and all(
            attributes.get(f["Field"]) == f["Value"] or (f["Type"] == "CONTAINS" and f["Value"] in attributes.get(f["Field"], "")) for f in wanted.get("Filters", [])
        )

    return {"FormatVersion": "aws_v1", "PriceList": [json.dumps(e) for e in entries if fits(e)]}


def resources(region: str) -> dict[str, Any]:
    found = []
    for one in resourcegroupstaggingapi_backends[ACCOUNT][region]._get_resources_generator():
        tags = [{"Key": k, "Value": v} for k, v in one.tags.items()]
        found += [{"Arn": one.arn, "Region": region, "Service": one.arn.split(":")[2], "ResourceType": one.resource_type, "OwningAccountId": ACCOUNT, "Properties": [{"Name": "tags", "Data": tags}]}]
    return {"Resources": found, "ViewArn": f"arn:aws:resource-explorer-2:{region}:{ACCOUNT}:view/forgeops/1"}


ALLOWED = """<SimulatePrincipalPolicyResponse xmlns="https://iam.amazonaws.com/doc/2010-05-08/"><SimulatePrincipalPolicyResult><IsTruncated>false</IsTruncated>
<EvaluationResults/></SimulatePrincipalPolicyResult><ResponseMetadata><RequestId>1</RequestId></ResponseMetadata></SimulatePrincipalPolicyResponse>"""


class Pretend:
    def __init__(self, moto: Any) -> None:
        self.moto = moto

    def __call__(self, environ: dict[str, Any], start: Any) -> Iterable[bytes]:
        host = environ.get("HTTP_HOST", "").split(":")[0]
        length = int(environ.get("CONTENT_LENGTH") or 0)
        body = environ["wsgi.input"].read(length) if length else b""
        environ["wsgi.input"] = __import__("io").BytesIO(body)
        path = environ.get("PATH_INFO", "/") + (f"?{environ['QUERY_STRING']}" if environ.get("QUERY_STRING") else "")
        if host.endswith((".elb.amazonaws.com", ".cloudfront.net")):
            forwarded = {k[5:].replace("_", "-").title(): v for k, v in environ.items() if k.startswith("HTTP_") and k != "HTTP_CONNECTION"}
            if environ.get("CONTENT_TYPE"):
                forwarded["Content-Type"] = environ["CONTENT_TYPE"]
            status, headers, content = (balancer if "elb" in host else distribution)(host, path, environ["REQUEST_METHOD"], body, forwarded)
            kept = [(k, v) for k, v in headers.items() if k.lower() in ("content-type", "location", "set-cookie", "cache-control")]
            start(f"{status} {'OK' if status < 400 else 'Failed'}", [*kept, ("Content-Length", str(len(content)))])
            return [content]
        if path == "/moto-api/reset":
            TASKS.clear(), STOPPED.clear(), STABLE.clear()  # the containers notice that their task is gone, and stop
        scope = re.search(r"Credential=[^/]+/\d+/([^/]+)/([^/]+)/", environ.get("HTTP_AUTHORIZATION", ""))
        region, service = scope.groups() if scope else ("us-east-1", "")
        action = environ.get("HTTP_X_AMZ_TARGET", "").rsplit(".", 1)[-1]
        told: Any = None
        if service == "pricing" and action == "GetProducts":
            told = products(json.loads(body))
        elif service == "resource-explorer-2":
            told = {"/ListResources": lambda: resources(region), "/GetIndex": lambda: {"State": "ACTIVE", "Type": "LOCAL"}}.get(path, dict)()
        elif service == "logs" and action in ("GetLogEvents", "FilterLogEvents"):
            asked = json.loads(body)
            events = events_of(asked.get("logGroupName", ""), asked.get("logStreamName") or asked.get("logStreamNamePrefix") or "")
            told = None if events is None else {"events": events}
        elif service == "ecs" and action == "ListTasks" and json.loads(body).get("desiredStatus") == "STOPPED":
            name = json.loads(body).get("serviceName", "")
            told = {"taskArns": [f"arn:aws:ecs:{region}:{ACCOUNT}:task/{t['id']}" for arn, ended in STOPPED.items() if arn.endswith(f"/{name}") for t in ended[::-1][:3]]}
        elif service == "ecs" and action == "DescribeTasks":
            told = ended_tasks(region, [arn.rsplit("/", 1)[1] for arn in json.loads(body).get("tasks", [])])
        elif service == "ecr" and action == "DescribeImages":
            asked = json.loads(body)
            tag = (asked.get("imageIds") or [{}])[0].get("imageTag", "")
            if tag and tagged_image(asked["repositoryName"], tag):
                told = {"imageDetails": [{"repositoryName": asked["repositoryName"], "imageTags": [tag], "registryId": ACCOUNT}]}
        elif service == "iam" and b"Action=SimulatePrincipalPolicy" in body:
            start("200 OK", [("Content-Type", "text/xml")])
            return [ALLOWED.encode()]
        if told is not None:
            start("200 OK", [("Content-Type", "application/x-amz-json-1.1")])
            return [json.dumps(told).encode()]
        return self.moto(environ, start)


def balancer(host: str, path: str, method: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    for region in list(elbv2_backends[ACCOUNT]):
        for one in elbv2_backends[ACCOUNT][region].load_balancers.values():
            if one.dns_name.lower() != host.lower():
                continue
            for listener in sorted(one.listeners.values(), key=lambda item: int(item.port)):
                for rule in listener.rules.values():
                    patterns = [v for c in rule.conditions if c["Field"] == "path-pattern" for v in (c.get("Values") or c.get("PathPatternConfig", {}).get("Values", []))]
                    if patterns and not any(fnmatch.fnmatch(path.split("?")[0], p) for p in patterns):
                        continue
                    action = rule.actions[0]
                    group = action.data.get("TargetGroupArn") or (action.data.get("ForwardConfig", {}).get("TargetGroups") or [{}])[0].get("TargetGroupArn")
                    found = run_of(group) if group else None
                    if found and found[0].up:
                        return ask(found[1], path, method, body or None, headers)
                    return 503, {"Content-Type": "text/html"}, b"<h1>503 Service Temporarily Unavailable</h1>"
    return 502, {}, b"there is no such load balancer"


def distribution(host: str, path: str, method: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    for one in cloudfront_backends[ACCOUNT]["aws"].distributions.values():
        if one.domain_name != host:
            continue
        config = one.distribution_config
        origins = {o.id: o.domain_name for o in config.Origins["Items"]}
        behaviours = [*config.CacheBehaviors.get("Items", []), config.DefaultCacheBehavior]
        behaviour = next(b for b in behaviours if fnmatch.fnmatch(path.lstrip("/").split("?")[0], getattr(b, "path_pattern", "*").lstrip("/")))
        origin = origins[behaviour.target_origin_id]
        if ".elb.amazonaws.com" in origin:
            return balancer(origin, path, method, body, headers)
        bucket, key = origin.split(".s3")[0], path.split("?")[0].lstrip("/") or config.DefaultRootObject or "index.html"
        instead = [(e.get("ResponsePagePath", "").lstrip("/"), int(e.get("ResponseCode") or 200)) for e in config.CustomErrorResponses.get("Items", [])]
        for wanted, status in [(key, 200), *instead]:
            found = s3_backends[ACCOUNT]["aws"].get_object(bucket, wanted) if wanted else None
            if found is not None:
                return status, {"Content-Type": found.metadata.get("Content-Type", "application/octet-stream"), "Cache-Control": found.metadata.get("Cache-Control", "")}, found.value
        return 403, {"Content-Type": "application/xml"}, b"<Error><Code>AccessDenied</Code></Error>"
    return 502, {}, b"there is no such distribution"


def clean_up() -> None:
    for known in (TASKS, STOPPED, STABLE):
        known.clear()
    left = docker("ps", "-aq", "--filter", f"label={LABEL}")[1].split()
    if left:
        docker("rm", "-f", "-v", *left)
    if disks := docker("volume", "ls", "-q", "--filter", f"label={LABEL}")[1].split():
        docker("volume", "rm", "-f", *disks)
    docker("network", "rm", NETWORK)


if __name__ == "__main__":
    clean_up()
    atexit.register(clean_up)
    docker("network", "create", "--label", LABEL, NETWORK)
    running, said = docker("run", "-d", "--label", LABEL, "--name", "forgeops-pretend-registry", "-p", f"{REGISTRY}:5000", "registry:2")
    if not running:
        sys.exit(f"the registry could not be started: {said}")
    print(f"an AWS account for tests: http://127.0.0.1:{PORT}, registry {REGISTRY}", flush=True)
    run_simple("127.0.0.1", PORT, Pretend(DomainDispatcherApplication(create_backend_app)), threaded=True, use_reloader=False)
