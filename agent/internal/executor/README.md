# `internal/executor` — the named operations, and the only place that changes files

Everything the server may ask of an agent is one named operation: the closed list is in `operations.go`, and
`dispatcher.go` carries each one out. There is none that runs a command somebody else has chosen. Each arrives in an
envelope whose signature has been checked, and is checked against ForgeOps' own rules once more before it runs
(`policy_gate.go`).

| What                                                                          | Where                                                             |
| :---------------------------------------------------------------------------- | :---------------------------------------------------------------- |
| Building and starting what a plan delivers: Docker, Compose, Kubernetes, Helm | `deployment.go`, `deliver*.go`                                    |
| Infrastructure: working out, pricing, carrying out exactly that               | `infrastructure.go`, `aws.go`                                     |
| Containers, images, workloads, rollouts, logs                                 | `docker.go`, `image.go`, `kubernetes.go`, `rollout.go`, `logs.go` |
| Reading the project, checking files, running its own tools                    | `scan.go`, `inventory.go`, `validate.go`, `devtools.go`           |
| Git: a clone, a commit, a pull request; Argo CD                               | `clone.go`, `registry.go`, `argocd.go`                            |
| Writing files, with a backup of each                                          | `internal/mutate`                                                 |

`apply_gate.go`, `build_gate.go`, `consistency.go`, `diagnostics.go`, `final_gate.go`, `workload_gate.go` and
`workload_verifier.go` belong to an earlier way of deploying. Nothing but their own tests calls them.

## Why `internal/mutate` is nested

Go's nested-`internal` rule means a package under `agent/internal/executor/internal/…` is
importable **only** by packages rooted at `agent/internal/executor/`. That is a
compile-time boundary, not a convention: a package elsewhere in the module that imports
`mutate` **does not build**. Design §2.2.1 calls this the strongest available enforcement
because it needs no lint, no review step and no discipline.

Two fixtures prove the rule is in force rather than merely intended, and both are needed:

- `agent/testdata/chokepoint/outsider` sits outside the subtree and **must not compile**;
- `internal/executor/testdata/insider` sits inside it and **must compile**.

Without the second, the first would also pass if `mutate` were simply broken.
`internal/executor/internal/mutate/boundary_test.go` builds each by explicit path and
asserts the failure message names the internal rule, so a build that broke for an
unrelated reason cannot be read as the boundary holding. `scripts/check-chokepoint.sh`
makes the same assertion over the whole import graph in CI.

Both fixture directories are named `testdata`, so `go build ./...` and `go test ./...`
never build them as part of the module.

Design references: §2.2.1, §10.1, §10.5, §17.1 D-45, §17.1 D-59.
