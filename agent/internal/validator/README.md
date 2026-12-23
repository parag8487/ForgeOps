# `internal/validator`

Checks files with the real tools where they are installed: YAML and Compose, Kubernetes manifests against their schemas, Helm
charts, OpenTofu modules. Each tool runs with a time limit, in the environment the agent was started with; the values ForgeOps
keeps for a deployment are not in it. A tool that is missing is reported as missing, never as a success.
