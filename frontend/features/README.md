# `features/`: what the pages are made of

One folder for each subject. Everything here reads the API through TanStack Query (`lib/api`), and nothing shows sample data:
what is not known is said to be unknown.

| Folder                                        | What is in it                                                                                                                      | Page                                                                                       |
| :-------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------- |
| `engineer/`                                   | The way from the score to a deployment (`PlanFlow` and its steps), repairs, changes to what runs, and the engineer beside the page | `/projects/[id]/deploy`, and the panel everywhere                                          |
| `deployments/`                                | One deployment from its priced plan to its end, looking after it, its history, automatic runs, and what runs everywhere            | `/deployments`, `/projects/[id]/deployments/[id]`, `/projects/[id]/autonomous-deploy/[id]` |
| `cloud/`                                      | Connecting an AWS account, what is in it, and where an environment lives                                                           | `/settings/integrations`, and in the deploy page                                           |
| `policies/`                                   | Rules from a sentence, tried before they are kept                                                                                  | `/policies`                                                                                |
| `approvals/`                                  | What waits for a yes, with who asked, why, and the difference                                                                      | `/approvals`                                                                               |
| `projects/`, `codebase/`, `readiness/`        | Projects, reading them, and their score                                                                                            | `/projects`, `/readiness`                                                                  |
| `environments/`, `releases/`, `vault/`        | Environments with their values, promoting from one to the next, and secrets                                                        | in a project, `/vault`                                                                     |
| `agent/`                                      | Installing, connecting and removing an agent                                                                                       | `/pairing`, `/onboarding`                                                                  |
| `incidents/`, `monitoring/`, `notifications/` | What failed, what was measured, and what was told                                                                                  | `/incidents`, `/monitoring`                                                                |
| `integrations/`, `models/`                    | GitHub, Vercel, and the keys of AI providers                                                                                       | `/settings/integrations`, `/models`                                                        |
| `audit/`, `devtools/`, `hostops/`             | The audit chain, the project's own tools, containers and workloads                                                                 | `/audit`, in a project                                                                     |
| `commands/`, `rollouts/`, `learning/`         | Parts that no page shows yet. What the engineer remembers is in `engineer/Remembered.tsx`                                          |                                                                                            |

A page that a role cannot use says so (`hooks/use-role.ts`). The server decides either way.
