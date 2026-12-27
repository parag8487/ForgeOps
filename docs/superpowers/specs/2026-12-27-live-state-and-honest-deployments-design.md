# Live state, an engineer who acts, and deployments that say beforehand what cannot work

**Date:** 2026-12-27
**Reason:** one afternoon of real use by the owner. Every point below is something that happened.

## What was found, and why

| What the user saw                                                                   | Cause                                                                                                                |
| ----------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| "Try again" on Readiness after deleting a project                                   | The picker chose the first entry of a list that still held the deleted project                                       |
| The project just added is not the one shown next                                    | Nothing made it the current one                                                                                      |
| The repository search takes one letter                                              | The panel, search box included, is replaced by "Reading…" for every letter                                           |
| "Deploy to Cloudflare Pages" went to Vercel                                         | No step can reach Cloudflare. The model used the kind `vercel` for it and nothing compared the two                   |
| Deployments is empty after a successful deployment to Vercel                        | Only what the agent delivers has a row in `deployments`                                                              |
| Eleven minutes of building for an AWS account that refuses containers and databases | The refusal was known since the account was connected, and only read while planning, which had happened before that  |
| The repair gave up                                                                  | Three right diagnoses were refused because the quoted log line was too long or not copied exactly                    |
| "Your deployment is not running" while it ran                                       | A running deployment was one line among two hundred, without its step, its age or its log                            |
| "Go to the vault and add dummy values" only got a link                              | The engineer could only talk                                                                                         |
| 0 files in the terminal, `--replace` needed and not said                            | The agent reads before the copy arrives, reports no count of a scan, and wants a flag for what the code already says |
| No G1 to G8                                                                         | The run page shows only the steps of the plan                                                                        |

## What is built

1. **One stream of what changes** (`GET /api/v1/live`). The server compares a small picture of the caller's projects, agents,
   scans, runs and deployments once a second and sends what is different, with a plain sentence where a person wants to know.
   Every page refreshes what the change concerns; the engineer shows the sentence at once, without asking a model.
2. **Everything delivered has a row in `deployments`**, also Vercel, GitHub and Cloudflare Pages. So the list, the links, the
   history, the engineer and the removal work for all of them. Runs from before get theirs in a migration.
3. **"Can this work?" before anything starts.** The files and the plan are compared with what is connected: closed AWS
   services, an expired sign-in, missing values, no agent, no Docker, a step that names another platform than it goes to, a lock
   file that does not match. Each finding says what to choose instead. The same check serves the page, automatic mode and the engineer.
4. **Nothing is left behind.** When a first deployment to AWS fails for good, what it had made is taken down by itself. Where
   something had worked before, nothing is deleted and the page says what is there and what it costs.
5. **The engineer acts.** An answer can carry actions out of a closed list, each carried out through the same endpoint a page
   uses, as the user. What costs money or deletes something is put to the user as a button first.
6. **Cloudflare Pages as a kind of its own**, delivered by the agent. Every website it makes carries the setting
   `FORGEOPS_PROJECT` with the project's id, and only one with that mark is ever written to or deleted.
7. **G1 to G8 on the run page**, computed on the server from the stages, the phase of the delivery and the repairs.
8. **The agent** replaces an old pairing when it is given a new code, says that the files are coming, and reports how many it read.

## What stays as it is

No template, one engine for both modes, Gemini only, nothing deleted that somebody may need, no secret value in a prompt or a log.
