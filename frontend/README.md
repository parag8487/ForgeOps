# ForgeOps frontend

Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS, TanStack Query. The pages are in `app/(shell)`, and what they are
made of is in [`features/`](features/README.md).

| Page                                              | What it is for                                                                               |
| :------------------------------------------------ | :------------------------------------------------------------------------------------------- |
| `/`                                               | What is missing before something can be deployed, and what waits for you                     |
| `/onboarding`                                     | Seven steps from an empty installation to something that runs                                |
| `/projects`, `/projects/[id]`                     | Projects, their environments, values and history                                             |
| `/readiness`                                      | The score of a project, with every finding                                                   |
| `/deploy`, `/projects/[id]/deploy`                | From the score to a deployment: questions, files, prompt, writing, delivery                  |
| `/projects/[id]/autonomous-deploy/[run]`          | An automatic run while it works                                                              |
| `/deployments`, `/projects/[id]/deployments/[id]` | Everything that runs and what it costs, and one deployment with all that can be done with it |
| `/approvals`                                      | What waits for a yes                                                                         |
| `/policies`                                       | Rules for what may be changed                                                                |
| `/vault`                                          | Secrets. A value goes in and is never shown again                                            |
| `/incidents`, `/monitoring`                       | What failed, and what is measured                                                            |
| `/pairing`                                        | The computers with an agent                                                                  |
| `/analysis`                                       | What an OpenTofu plan would do, from its JSON                                                |
| `/models`, `/settings/integrations`               | AI providers, GitHub, Vercel and AWS                                                         |
| `/audit`                                          | What was changed and by whom. An administrator can also have the chain checked               |

## How it is built

- The access token lives in memory only (`lib/session.ts`). The session is a cookie that no script can read.
- Every error of the API is an RFC 9457 document, and its own words are shown (`lib/api`).
- What takes longer is streamed (`features/engineer/useEngineerStream.ts`). Leaving a page does not stop the engineer, a
  deployment or an automatic run: the server finishes them and keeps the result. Writing the files step by step is the
  exception. It stops when the page is left, and has to be started again.
- What a role cannot do is not offered (`hooks/use-role.ts`). The server decides either way.
- **Next.js 16 differs from what you may know.** Read the guide in `node_modules/next/dist/docs/` before writing new code.

## Working on it

```sh
pnpm install
pnpm dev                    # http://localhost:3000, with NEXT_PUBLIC_API_BASE_URL pointing at a backend
pnpm test                   # Vitest
pnpm tsc --noEmit && pnpm eslint . && pnpm prettier --check .
pnpm test:e2e               # Playwright: the shell alone. The other suites need a running ForgeOps, see playwright.config.ts
```
