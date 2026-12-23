#!/usr/bin/env python
# SPDX-License-Identifier: Apache-2.0
"""A Gemini that is played, for the browser tests.

It speaks the part of Google's API that ForgeOps uses and answers each of the engineer's tasks with one fixed answer for
the fixture project, so a walk through the pages needs no key, costs nothing and always sees the same words. It is started
by the end-to-end stack only, with `GOOGLE_BASE_URL` pointing at it. The product has no copy of anything that is in here.

    python scripts/ci/scripted_gemini.py [port]
"""

from __future__ import annotations

import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SEEN = {"path": "server.js", "quote": "createServer"}


def _ask(
    name: str, ask: str, *options: tuple[str, str, str], **more: Any
) -> dict[str, Any]:
    return {
        "id": name,
        "ask": ask,
        "why": "It decides which files are needed.",
        "kind": "one",
        "options": [
            {"id": key, "label": label, "detail": detail}
            for key, label, detail in options
        ],
        "recommended": [options[0][0]],
        "because": "This is a small service with one process.",
        "evidence": [SEEN],
        **more,
    }


ASKED = {
    "target": _ask(
        "target",
        "Where should it run?",
        (
            "cluster",
            "A Kubernetes cluster you have",
            "Three manifests, applied by the agent.",
        ),
        ("here", "On your own computer", "Free, with Docker."),
        ("aws", "On AWS, with Fargate", "About 40 dollars a month."),
    ),
    "packaging": _ask(
        "packaging",
        "Should it be a container?",
        ("image", "Yes, one image", "The same everywhere."),
        ("source", "No, from source", "Only where a platform builds it."),
    ),
    "scaling": _ask(
        "scaling",
        "How many copies should run?",
        ("one", "One", "Enough for a start."),
        ("auto", "Between one and four, by load", "Automatic scaling."),
    ),
    "recovery": _ask(
        "recovery",
        "What should happen when it crashes?",
        ("restart", "Start it again", "Kubernetes does this by itself."),
        ("nothing", "Leave it, and tell me", ""),
    ),
}
SETTLED = {
    "exposure": "It is reached through the cluster's ingress.",
    "data": "It stores nothing.",
    "config_secrets": "It reads no secret.",
    "cicd": "Nothing is built automatically yet, and nobody asked for it.",
    "observability": "It logs to its output, which the cluster collects.",
    "environments": "One environment is enough for now.",
    "cost_security": "It runs on a cluster that is paid for already.",
    "ml": "There is no model in this project.",
}
CONSULTATION = {
    "understanding": {
        "summary": "A small HTTP service in Node.js without dependencies.",
        "services": [
            {
                "name": "web",
                "path": ".",
                "kind": "api",
                "runs_with": "node server.js",
                "port": 3000,
            }
        ],
        "concerns": [
            {
                "title": "Nothing says how it is run",
                "detail": "There is no image yet.",
                "severity": "warning",
                "evidence": [SEEN],
            }
        ],
    },
    **{
        topic: {"questions": [question], "settled": ""}
        for topic, question in ASKED.items()
    },
    **{topic: {"questions": [], "settled": said} for topic, said in SETTLED.items()},
}

FILES = {
    "Dockerfile": """FROM node:22.12.0-alpine
WORKDIR /app
COPY package.json server.js ./
USER node
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:3000/healthz >/dev/null || exit 1
CMD ["node", "server.js"]
""",
    "k8s/deployment.yaml": """apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 1
  selector:
    matchLabels: {app: web}
  template:
    metadata:
      labels: {app: web}
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
      containers:
        - name: web
          image: forgeops-e2e-web:1.0.0
          ports: [{containerPort: 3000}]
          readinessProbe:
            httpGet: {path: /healthz, port: 3000}
          livenessProbe:
            httpGet: {path: /healthz, port: 3000}
          resources:
            requests: {cpu: 50m, memory: 64Mi}
            limits: {cpu: 250m, memory: 128Mi}
""",
    "k8s/service.yaml": """apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector: {app: web}
  ports: [{port: 80, targetPort: 3000}]
""",
    "k8s/ingress.yaml": """apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: web
spec:
  rules:
    - http:
        paths:
          - path: /
            pathType: Prefix
            backend: {service: {name: web, port: {number: 80}}}
""",
}
WHY = {
    "Dockerfile": "Builds the image",
    "k8s/deployment.yaml": "Runs the service",
    "k8s/service.yaml": "Gives it an address in the cluster",
    "k8s/ingress.yaml": "Lets people reach it",
}
PROPOSAL = {
    "decisions": [
        {"decision": one["id"], "files": ["k8s/deployment.yaml"]}
        for one in ASKED.values()
    ],
    "files": [
        {
            "path": path,
            "purpose": why,
            "because": "You chose a cluster.",
            "needed": path != "k8s/ingress.yaml",
            "details": [
                {
                    "id": "probe",
                    "label": "A health check",
                    "why": "So a stuck copy is replaced.",
                    "recommended": True,
                }
            ]
            if path in ("Dockerfile", "k8s/deployment.yaml")
            else [],
        }
        for path, why in WHY.items()
    ],
    "delivery": [
        {
            "kind": "kubernetes",
            "title": "Run it in your cluster",
            "what_happens": "Builds the image, gives it to the cluster and applies three manifests.",
            "files": ["k8s/deployment.yaml", "k8s/service.yaml", "k8s/ingress.yaml"],
            "settings": {
                "namespace": "default",
                "images": [
                    {
                        "name": "forgeops-e2e-web:1.0.0",
                        "dockerfile": "Dockerfile",
                        "context": ".",
                    }
                ],
            },
        }
    ],
    "left_out": [{"what": "A database", "because": "The service stores nothing."}],
}
BRIEF = "\n".join(
    [
        "## Goal",
        "Run the service in the user's cluster.",
        "",
        "## The project",
        "`server.js` listens on 3000 and has no dependencies.",
        "",
        "## Decisions",
        "One image, one copy, started again when it crashes.",
        "",
        "## Files",
        "",
        *[f"### {path}\n{why}.\n" for path, why in WHY.items()],
        "## Delivery",
        "The agent builds the image and applies the manifests.",
        "",
        "## Rules",
        "Nothing else is written.",
    ]
)
DIAGNOSIS = {
    "what_happened": "The deployment did not come up.",
    "cause": "The image could not be started.",
    "evidence": [],
    "sure": "likely",
    "changes": [
        {
            "path": "Dockerfile",
            "why": "Give the service time to start before it is checked",
        }
    ],
    "user_must": [],
}


CORRECTED = {
    **FILES,
    "Dockerfile": FILES["Dockerfile"].replace(
        "--timeout=3s", "--timeout=3s --start-period=20s"
    ),
}


# ─── the same, for somebody who chooses AWS (`frontend/e2e/aws.spec.ts`) ───────

#: The shop that `pretend_aws_test.go` takes through its whole life in a simulated AWS. What is "written" here is what
#: that test carries out.
SHOP = (
    Path(__file__).resolve().parents[2] / "agent/internal/executor/testdata/shop"
    if len(Path(__file__).resolve().parents) > 2
    else Path("shop")
)
AWS_WHY = {
    "Dockerfile": "Builds the image",
    "infra/main.tf": "Everything it needs in AWS",
}
AWS_PROPOSAL = {
    "decisions": [
        {"decision": one["id"], "files": ["infra/main.tf"]} for one in ASKED.values()
    ],
    "files": [
        {
            "path": path,
            "purpose": why,
            "because": "You chose AWS.",
            "needed": True,
            "details": [],
        }
        for path, why in AWS_WHY.items()
    ],
    "delivery": [
        {
            "kind": "opentofu",
            "title": "Run it on AWS",
            "what_happens": "One container on Fargate behind a load balancer, with its secret from Parameter Store.",
            "files": ["infra/main.tf"],
            "settings": {
                "directory": "infra",
                "cloud": "aws",
                "environment": ["SESSION_SECRET"],
                "images": [
                    {"name": "web", "dockerfile": "Dockerfile", "context": "."}
                ],
            },
        }
    ],
    "left_out": [{"what": "A database", "because": "The service stores nothing."}],
}
IMPROVEMENT = {
    "summary": "It is small already. One thing costs more than it has to.",
    "ideas": [
        {
            "id": "logs",
            "title": "Keep the log for a week instead of two",
            "why": "Nobody has read further back than some days, and what is kept is paid for.",
            "saves_monthly": 0.03,
            "while_it_changes": "",
            "recommended": True,
            "changes": [
                {"path": "infra/main.tf", "why": "retention_in_days = 7 for the log"}
            ],
            "new_plan": False,
        }
    ],
}


def _for_aws(prompt: str) -> tuple[str, str] | None:
    """The answers for a plan that goes to AWS, or None when this one does not."""
    if "Argue with what was measured and with the prices above" in prompt:
        return "The log is kept for two weeks.", json.dumps(IMPROVEMENT)
    if "The user chose: On AWS" in prompt:
        if "Decide exactly which files have to be written or changed" in prompt:
            return "One module and one image.", json.dumps(AWS_PROPOSAL)
        if (
            "Write the prompt for the engineer who will write these files" in prompt
            and "### infra/main.tf" in prompt
        ):
            files = "".join(f"### {path}\n{why}.\n\n" for path, why in AWS_WHY.items())
            return (
                "It listens on 3000.",
                f"## Goal\nRun the shop on AWS.\n\n## Files\n\n{files}",
            )
    if "<<<FILE infra/main.tf>>>" in prompt:
        module = (SHOP / "infra/main.tf").read_text(encoding="utf-8")
        if "WHAT THE OWNER WANTS CHANGED" in prompt:
            module = module.replace("retention_in_days = 14", "retention_in_days = 7")
        bodies = {
            "Dockerfile": (SHOP / "Dockerfile").read_text(encoding="utf-8"),
            "infra/main.tf": module,
        }
        return "The module takes the image and the secret.", "\n".join(
            f"<<<FILE {path}>>>\n{body}<<<END>>>"
            for path, body in bodies.items()
            if f"<<<FILE {path}>>>" in prompt
        )
    return None


def _situation(says: str, operation: str, expected: str) -> dict[str, Any]:
    return {
        "says": says,
        "operation": operation,
        "environment": "",
        "now": "2026-12-25T12:00:00Z",
        "files": [{"path": "Dockerfile", "action": "delete"}],
        "expected": expected,
    }


#: What the journey asks for before it takes the written files back.
RULE = {
    "possible": True,
    "cannot": "",
    "name": "What is written stays",
    "says": "Written files are not taken back. Everything else goes on as before.",
    "rego": """default decision := "allow"

decision := "deny" if input.operation == "changeset.revert"

reason := "Ask the owner of the project first."
""",
    "examples": [
        _situation("somebody takes the files back", "changeset.revert", "deny"),
        _situation("files are written", "changeset.apply", "allow"),
        _situation("a deployment starts", "deployment.apply_manifests", "allow"),
    ],
}


def answer_to(prompt: str) -> tuple[str, str]:
    """The thought and the answer for one of the engineer's tasks, told apart by the words the task is given in."""
    if (aws := _for_aws(prompt)) is not None:
        return aws
    if "Work out what has to be decided before this project is deployed" in prompt:
        return "It is one process without a database.", json.dumps(CONSULTATION)
    if "Decide exactly which files have to be written or changed" in prompt:
        return "A cluster needs an image and three manifests.", json.dumps(PROPOSAL)
    if "Write the prompt for the engineer who will write these files" in prompt:
        return "Everything that was decided has to be in it.", BRIEF
    if "You write the rule, you say in plain words what it does" in prompt:
        return "Taking files back is one operation.", json.dumps(RULE)
    if "reviewing a colleague's files" in prompt:
        return "The port is the same everywhere.", json.dumps({"findings": []})
    if "Decide whether what they just did" in prompt:
        return "", json.dumps(
            {"worth_saying": False, "kind": "advice", "text": "", "because": ""}
        )
    if wanted := re.findall(r"^<<<FILE (.+?)>>>$", prompt, re.M):
        named = [path for path in dict.fromkeys(wanted) if path in FILES]
        files = CORRECTED if "THE FAILURE YOU ARE REPAIRING" in prompt else FILES
        return "The service listens on 3000.", "\n".join(
            f"<<<FILE {p}>>>\n{files[p]}<<<END>>>" for p in named
        )
    if "Find out why this failed and what fixes it" in prompt:
        # The quote has to be in the output, which is a different one in every run.
        output = prompt.partition("The exact output:")[2].strip().splitlines()
        return "The error names the image.", json.dumps(
            DIAGNOSIS | {"log_quote": output[0][:300] if output else ""}
        )
    return "", "This is a small service, and everything it needs is in your plan."


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: Any) -> None:
        return

    def _json(self, status: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802 - the base class names it
        self._json(200, {"status": "ok", "models": []})

    def do_POST(self) -> None:  # noqa: N802 - the base class names it
        body = json.loads(
            self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}"
        )
        prompt = "\n".join(
            str(part.get("text", ""))
            for turn in [
                body.get("systemInstruction") or {},
                *(body.get("contents") or []),
            ]
            for part in turn.get("parts") or []
        )
        thought, answer = answer_to(prompt)
        usage = {
            "promptTokenCount": len(prompt) // 4,
            "candidatesTokenCount": len(answer) // 4,
        }
        if ":streamGenerateContent" not in self.path:
            self._json(
                200,
                {"candidates": [_said(answer, finish="STOP")], "usageMetadata": usage},
            )
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close")
        self.end_headers()
        if thought:
            self._frame({"candidates": [_said(f"**{thought}**\n", thought=True)]})
        # In pieces and with pauses, because "it grows while it is written" is one of the things the tests look at.
        size = max(len(answer) // 12, 1)
        for at in range(0, len(answer), size):
            self._frame({"candidates": [_said(answer[at : at + size])]})
            time.sleep(0.05)
        self._frame({"candidates": [_said("", finish="STOP")], "usageMetadata": usage})
        self.close_connection = True

    def _frame(self, body: dict[str, Any]) -> None:
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()


def _said(
    text: str, *, thought: bool = False, finish: str | None = None
) -> dict[str, Any]:
    part = {"text": text, **({"thought": True} if thought else {})}
    return {
        "content": {"role": "model", "parts": [part]},
        **({"finishReason": finish} if finish else {}),
    }


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    print(f"a played Gemini listens on {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()  # noqa: S104 - a container of the test stack
