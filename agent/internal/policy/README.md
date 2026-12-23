# `internal/policy`

Open Policy Agent inside the agent. `evaluator.go` loads the bundle with ForgeOps' own rules, which the agent got when it was
paired or connected, and answers for each command whether it is allowed. Without a bundle, or with another one than the
command names, everything is refused.

The rules an organisation wrote itself are decided by the server and are not here.
