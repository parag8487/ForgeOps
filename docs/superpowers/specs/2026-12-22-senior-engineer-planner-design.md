# One senior-engineer engine for manual and automatic mode

Status: **built** (2026-12-23). [How a deployment is made](../../architecture/overview.md#how-a-deployment-is-made) describes it as it
is. This page keeps why it was built, what was decided, and what was found on the way. AWS has
[a design of its own](2026-12-23-aws-design.md).

## What the check found (2026-12-22, commit 4627855)

Evidence from the development database: 21 automatic runs, 7 succeeded, and **all 7 were simulations**.
Both real runs failed (stale agent heartbeat; `MissingGreenlet`).

### Templates, by place

| Where                                                                                    | What it did                                                                                                       |
| ---------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `generation/service.py` `_render`, `_stream_from_template`, `_apply_floor`               | Canned files replaced the model's rejected ones, or the whole run; a compose file was always added                |
| `generation/iac_renderers.py`, `project_hygiene_renderers.py`                            | Bodies for the above                                                                                              |
| `deployments/autonomous_gates.py` G2 `deterministic_template`                            | Separate Dockerfiles; the unknown-stack one ran `sleep infinity`                                                  |
| `recovery/ai_resolver.py`                                                                | Four Node.js Dockerfiles, for any language. Only in simulation                                                    |
| `agent/internal/executor/project_detector.go`, `deployment.go`                           | Dockerfiles for about 10 stacks, plus "healers" that rewrote the approved file for the build and then restored it |
| `frontend/features/projects/generation-prompt.ts`, `DeploymentAiResolver.tsx`            | Predefined prompt text, assembled in the browser                                                                  |
| `generation/template_library.py`, `template_fallback.py`, `renderers.py`, `templates.py` | Unused; only tests imported them                                                                                  |
| `policies/templates.py`                                                                  | Two ready-made rules, whose text no decision ever read                                                            |

All of it is gone. `scripts/check-nothing-is-canned.py` runs in CI, so that it stays away.

### Defects

- A second readiness engine (`deployments/readiness.py`), used by tests only. Neither knew the target, so a static site lost
  points for having no Kubernetes.
- Automatic mode always asked for a Dockerfile (plus compose) with the prompt "Generate deployment artifacts", and never
  passed the chosen model.
- Automatic recovery called Ollama directly. A container that crashed at start got no AI help.
- "Resolve with AI" derived the files it may write from failing readiness checks, not from the error.
- Its approve button showed "Applied to Disk!" even when the approval had failed.
- A run without named files gave the model at most 6 excerpts of 1,200 characters.
- The backend's scanner skipped every dot-directory, so `.github/workflows` was never seen, and garbled binary files. The
  agent's left out binaries and files over 1 MB without a word, so model weights were invisible.
- `iac.apply` had no HTTP route, so AWS, Google Cloud and Azure could not be reached.
- `ollama` and `ollama-secondary` started with the default stack. The `gemini-3-flash` endpoint answered 404.

## Decisions

One API, used by the browser in manual mode and by the worker in automatic mode:

1. **Readiness.** The score exists before anything else is offered. It is plain code, and what the plan has no use for is not
   counted.
2. **Questions.** The model reads the whole project. Target, packaging, scaling and recovery are always asked. Every other
   topic is asked, or settled with a reason and the line of the project it comes from.
3. **Files.** Each with its purpose and contents. The user keeps, drops and adjusts them.
4. **Prompt.** Written when the button is pressed, from the score, the answers and the files. The user can edit it, and the
   files it names are the files that are written.
5. **Writing.** Exactly those files. What does not pass the checks goes back with the exact complaint. A run that cannot do it
   fails and says why.
6. **Delivery** through the existing approval path. The agent builds the approved bytes unchanged.
7. **Repair.** The server supplies the exact output, the files, the whole project and every earlier attempt. The diagnosis has
   to quote a line that is in the output, and only the files that caused it are corrected, the application's own code included
   when the cause is there. Automatic does this three times at most.

The engineer beside the user sees which kind of action somebody took and what the server knows about the project, never what
they typed. It speaks at most 20 times an hour, says nothing twice, and can be switched off.

**A rule for changes is written the same way.** Somebody says what it should do, and the engineer writes it. The examples it is
shown on are the engineer's, and their answers come from the OPA that decides.

## Found while it was built

What users would have met, and what is fixed now:

- Every command to an agent was cut off after 30 minutes, although a deployment may take 45. An error an agent reported for a
  read made the page wait for a timeout.
- A Kubernetes or Helm deployment with an unchanged tag kept the old containers and reported success. "Roll back" rebuilt
  today's code.
- Automatic mode could never start in the worker, and could block itself.
- Variables and secrets never reached a deployment. The vault lived in memory only.
- An environment that asks for a confirmation was ignored, or asked twice. "Reject" among the approvals answered with an
  error.
- What somebody wrote as a rule had no effect, and rules for all projects held for other organisations as well.
- No route asked what a role may do, apart from a few. A viewer could deploy.
- About 50 routes let a signed-in user of another organisation act on an id. One listed and could revoke everybody's agents.
- Tokens travelled in addresses. The Vercel token was in the browser's storage. Receipts were signed with a constant from the
  source.
- An agent tried to push images to Docker Hub when a plan named no registry.

## Left for later

- Kubernetes "start again" after a pause goes to one copy.
- Some features have an API and no page yet: the command center, the release pipeline, rollouts.
- The pages offer the published agent. What is described here needs a newer one than v0.1.3.
