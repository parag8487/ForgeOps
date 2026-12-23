# SPDX-License-Identifier: Apache-2.0
"""A rewrite that drops a property the file already had is named, so nobody approves it unknowingly.

THE REPORTED FAILURE. A user scored a project at 90, followed the recommendation the product printed,
generated, approved, and scored again: 85. Generation had replaced a 1301-byte `k8s/deployment.yaml`
carrying a pinned image, CPU and memory requests and limits, and liveness and readiness probes, with a
345-byte one carrying none of them. Three readiness checks flipped and `orchestration` fell from
275/275 to 195/275. The score was right; the change set was not.

The fixtures below are that file, before and after, trimmed only of comments.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.core.content_regression import (
    properties_lost,
    regression_findings,
)

#: The 1301-byte Deployment that scored 90.
COMPLIANT = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app.kubernetes.io/name: demo-service
  template:
    metadata:
      labels:
        app.kubernetes.io/name: demo-service
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
      containers:
        - name: demo-service
          image: demo-service:1.0.0
          ports:
            - name: http
              containerPort: 3000
          resources:
            limits:
              cpu: 250m
              memory: 256Mi
            requests:
              cpu: 50m
              memory: 128Mi
          livenessProbe:
            httpGet:
              path: /livez
              port: http
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
"""

#: The 345-byte Deployment the model produced.
DEGRADED = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: test-3
spec:
  replicas: 1
  selector:
    matchLabels:
      app: test-3
  template:
    metadata:
      labels:
        app: test-3
    spec:
      containers:
        - name: app
          image: test-3:latest
          ports:
            - containerPort: 8000
"""

PATH = "k8s/deployment.yaml"


@dataclass(frozen=True)
class Artifact:
    """The `.path`/`.content` surface the gate reads, without importing the generation domain."""

    path: str
    content: str


class TestTheReportedRegression:
    def test_it_names_every_property_the_rewrite_would_drop(self):
        lost = dict(properties_lost(PATH, COMPLIANT, DEGRADED))

        # Exactly the three readiness checks that flipped from pass to fail on the user's project.
        assert set(lost) == {
            "kubernetes_resource_limits_declared",
            "kubernetes_probes_declared",
            "kubernetes_image_tags_pinned",
        }

    def test_the_finding_says_what_would_be_lost_and_what_to_do(self):
        findings = regression_findings([Artifact(PATH, DEGRADED)], {PATH: COMPLIANT})

        assert findings, "the rewrite must be named"
        joined = " ".join(findings)
        # The path prefix is what makes D-106's per-file withholding apply without further wiring.
        assert all(f.startswith(f"{PATH}: ") for f in findings)
        # Phrased as a LOSS, because "no liveness probe" reads as a pre-existing gap rather than as a
        # regression this change set would introduce.
        assert "would remove" in joined
        assert "lower the readiness score" in joined
        assert "unless the prompt decided against it" in joined


class TestWhatItMustNotRefuse:
    def test_identical_content_loses_nothing(self):
        assert properties_lost(PATH, COMPLIANT, COMPLIANT) == ()

    def test_an_unrelated_improvement_is_allowed_through(self):
        better = COMPLIANT.replace("replicas: 2", "replicas: 3")
        assert properties_lost(PATH, COMPLIANT, better) == ()

    def test_a_property_that_was_never_satisfied_is_not_a_regression(self):
        """The narrowest rule that makes the score monotone: it refuses a TRADE, not a gap.

        A Deployment that never declared probes is not made worse by a replacement that also does not,
        and demanding otherwise would turn every small edit into a full remediation.
        """
        assert properties_lost(PATH, DEGRADED, DEGRADED) == ()

    def test_a_rewrite_that_adds_the_missing_properties_is_allowed(self):
        # The direction the product is supposed to move in.
        assert properties_lost(PATH, DEGRADED, COMPLIANT) == ()

    def test_a_create_is_never_judged(self):
        """A file that did not exist cannot have lost anything, and an empty pre-image is not evidence."""
        assert regression_findings([Artifact(PATH, DEGRADED)], {}) == ()
        assert regression_findings([Artifact(PATH, DEGRADED)], {PATH: ""}) == ()
        assert regression_findings([Artifact(PATH, DEGRADED)], {PATH: "   \n"}) == ()

    def test_no_existing_index_disables_the_guard_rather_than_refusing_everything(self):
        assert regression_findings([Artifact(PATH, DEGRADED)], None) == ()

    def test_a_sibling_artifact_is_not_blamed_for_this_one(self):
        """Per-file, so the other artifacts in the run still reach the change set (D-106)."""
        findings = regression_findings(
            [Artifact(PATH, DEGRADED), Artifact("k8s/service.yaml", "apiVersion: v1\nkind: Service\n")],
            {PATH: COMPLIANT},
        )
        assert all(f.startswith(f"{PATH}: ") for f in findings)
        assert not any(f.startswith("k8s/service.yaml") for f in findings)


class TestUnparseableContent:
    def test_a_rewrite_of_an_unreadable_file_is_not_refused_on_that_basis(self):
        """A validator that cannot read either version establishes nothing.

        Refusing here would block a correct edit whenever a validator met a shape it did not expect,
        which is a worse failure than missing one regression — and the well-formedness check in the
        rest of the gate already covers output that does not parse.
        """
        assert properties_lost(PATH, ": not : valid : yaml :", DEGRADED) == ()

    def test_a_dockerfile_losing_its_healthcheck_is_refused(self):
        before = "FROM python:3.13.1-slim\nUSER 10001\nHEALTHCHECK CMD curl -f http://localhost:8000/health\n"
        after = "FROM python:3.13.1-slim\nUSER 10001\n"
        lost = dict(properties_lost("Dockerfile", before, after))
        assert "dockerfile_healthcheck_present" in lost

    def test_a_dockerfile_losing_its_pinned_base_image_is_refused(self):
        before = "FROM python:3.13.1-slim\nHEALTHCHECK CMD true\n"
        after = "FROM python:latest\nHEALTHCHECK CMD true\n"
        lost = dict(properties_lost("Dockerfile", before, after))
        assert "dockerfile_base_image_pinned" in lost
