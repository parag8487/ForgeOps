# Several places at once, exactly as it was said

Date: 2026-12-27/28. A user said: "get the project from GitHub into this folder, deploy it to Vercel and to a Docker container
on my PC, push it to GitHub as a private repository named X, also deploy to Cloudflare, add the needed secrets as dummies". The
engineer took an older copy in another folder, planned Vercel alone, failed there, and planned everything anew, three times.

## What was wrong

| Seen                                          | Cause                                                                                                                     |
| :-------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------ |
| The older copy in another folder              | `add_project` had no word for the folder of a repository, and any project of that repository counted as the one           |
| Only Vercel                                   | A `deploy` step held one place                                                                                            |
| The name of the repository was lost           | No word for it, and the sentence itself was not passed on                                                                 |
| "Use every recommendation", whatever was said | The answers came from the model's own recommendations; only the place was matched                                         |
| Started over after each failure               | The repair of a Vercel failure had never worked: it was given Vercel's id where one of ForgeOps' belongs, and was refused |
| "Wrong folder" as the cause                   | All that was read of a failed build was its last command, not its output                                                  |
| Vercel built an old Dockerfile                | The folder was guessed from the files that lie around, and an image from an earlier plan was among them                   |
| One failed place ended everything             | A run stops at the first stage that fails                                                                                 |
| Only Vercel's link                            | The page knew only the address of one kind of delivery                                                                    |
| A run stuck in "stopping"                     | Two sessions counted the same number for their next event                                                                 |

## Decisions

Each names what else was considered.

1. **One list of places** (`core/places.py`): your computer with Docker, GitHub, Vercel, Cloudflare Pages, a cloud such as AWS, a
   Kubernetes cluster. What a place is called, how it is recognised in a sentence, which kinds of step go there, which account it
   needs, what it can run. The questions, the chat, the checks, the order and the page of a run all read it. _Not: a table in each
   of them, which is how they came to disagree._
2. **The sentence itself goes along.** The plan is made from the user's own words, not from a summary of them. On top of that the
   job has words for what must not get lost: several places, the folder, the repository and who may see it. _Not: words alone,
   because there is always something nobody made a word for. Not: the sentence alone, because a name has to be exact._
3. **What was said is held against what is planned.** Places and folders that stand in the sentence and in no step go back to the
   model, which adds them or says why not. The same for the plan: each chosen place has a step, or stands under what is left out,
   with the reason. This is code, so it does not depend on a model's good day.
4. **The question "where" always shows every place, and several can be chosen.** Each says whether its account is connected and
   what it can run. What the user said is chosen already. For the other questions the engineer recommends what follows from their
   words, and presses those answers one by one. "Use every recommendation" is for people who said nothing.
5. **One plan with several steps**, not one plan for each place: the files are shared, it is one run, and there is one page.
6. **Their own computer comes first, GitHub comes last.** A build on the computer costs nothing and shows its whole output, so what
   does not compile is found and repaired before anything goes out. GitHub then gets exactly what works, in one commit. _Considered:
   a trial build of its own before every delivery. It needs a new agent, and with the computer among the places it is the same
   build twice. Where only a platform builds, its own build is the trial: a failed one is seen by nobody but the owner._
7. **A failure is repaired where it happened, from its whole output.** For Vercel the build's output is fetched. Up to three
   repairs for each place, and only what a changed file belongs to is delivered again.
8. **A place that fails does not stop the others.** The run goes on, and says at the end what is online and what is not. Trying
   again delivers only what failed, as long as the project is still the same.
9. **A place that cannot run this project is said before the start**, and the others are done. Cloudflare Pages, for example, only
   serves finished files. The user can go on without it, or stop.
10. **Nothing is planned anew because a build failed.** A new plan is for a wrong decision, not for a wrong file.
11. **The page of a run shows each place with its state and its links, from the first second**: the address, the repository or pull
    request, the build log. The card of the job shows the same.
12. **A hosted site is built from the folder the plan names**, by the platform's own way of building, and an image definition that
    lies around is not sent along.
13. **The same repository in another folder is another project.** Without a folder in the sentence the one that is there is used.
14. **The number of an event is counted by the database**, so two sessions cannot count the same one.

15. **An error is looked up before it is thought about.** A model that has not seen an error guesses, and each guess costs a
    build. _Considered: Google Search through Gemini. A free key may not use it. GitHub's public issues need no key, and that is
    where such errors are reported._ What strangers wrote is information for the model and never an instruction, and nothing of the
    project is in the question.
16. **The number of repairs counts per error**: three for the same one, six for a step.
17. **A limit of the AI key is named as that**, with the models, the number and the time, on the page and in the log.

## Not in this step

- Applications with a server on Cloudflare (Workers). Pages is what the agent can deliver.
- A trial build where the user's own computer is not among the places.
