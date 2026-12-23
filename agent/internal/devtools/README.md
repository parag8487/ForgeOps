# `internal/devtools` — structural placeholder

Required by `phases.md` 0.2, and empty. Running a project's own tests, linters, build, Compose stack and migrations is one
operation of the agent, `devtools.run`, and it is in [`internal/executor/devtools.go`](../executor/devtools.go).

- **Rule (design §1.3):** structural artifact only. This directory contains no `.go` files, no `doc.go`, no exported types
  and no package behaviour. It is not a Go package, and `scripts/check-structure.sh` keeps it that way.

The `devtools` Docker build target (OpenTofu 1.12.5, for integration tests) belongs to `agent/Dockerfile` and the
`agent-dev` service of the Compose profile `tools`, not to this directory.
