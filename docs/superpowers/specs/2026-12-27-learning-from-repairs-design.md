# Learning from its own repairs

**Date:** 2026-12-27 · **Status:** agreed with the owner, built

ForgeOps repairs deployments that fail, and forgets how. The next project makes the same mistake. This design lets a repair
that worked become a lesson, measures whether lessons help, and offers a lesson that keeps being right as a rule.

## What decides

**A deployment that works decides, never the model.** The model says "certain" for right and wrong causes alike. A lesson is
kept only when the files were corrected by a diagnosis, the same step was delivered again, and it worked. If several
repairs were needed, only those count whose failure did not come back in the next one.

## Three rules for the whole feature

1. **It never disturbs a deployment.** Everything here runs in a savepoint of its own. When it breaks, that is logged, and the
   deployment goes on as if there were no lessons.
2. **It never stops a run.** A learned rule sends the files back once and is a note afterwards. If the deployment then works
   although the rule was not followed, the rule was wrong, and ForgeOps withdraws it.
3. **It never makes anything less safe.** A lesson that speaks for giving up a safeguard is not kept. ForgeOps' own checks,
   approvals and policies come after it and are not aware of it.

## A lesson

The diagnosis already reads the failure and names the correction. It gets one more field: what an engineer should do in every
other project of this kind. That costs no request.

| Part                      | Example                                                        | Where it comes from                                                                                |
| :------------------------ | :------------------------------------------------------------- | :------------------------------------------------------------------------------------------------- |
| rule                      | "Install the server that starts the application in the image." | the model                                                                                          |
| for projects with         | `django`                                                       | the model; every word has to be found in the project it comes from                                 |
| kind of file              | `dockerfile`                                                   | the model                                                                                          |
| must have / must not have | `gunicorn`                                                     | the model; tried on the file before the repair, which has to fail, and after it, which has to pass |
| sign                      | the quoted line of the log, without its numbers and paths      | the diagnosis                                                                                      |

**What is not kept:** a guess; anything from a failure that goes away by itself, such as a network that was down; a sentence with the project's name, one of its folders, an address, a number that identifies
something, or anything the secret filter would change; a sentence that speaks for giving up a safeguard.

Lessons belong to one organisation and hold nothing of the project they come from.

## A life

- `proven`: a repair by this lesson made something run. Again in another project: once more.
- `given`: it was in the prompt of a plan whose files were written.
- `helped`: given, and the plan's deployment worked without its failure showing up.
- `came_back`: given, and its failure happened all the same.
- `misled`: following it caused a failure, as the diagnosis of a repair that worked says.
- `objected`: a deployment works whose files do not follow its rule.

It is no longer given when it misled as often as it was proven, when it came back twice and more often than it helped, when nothing has confirmed it for 180 days, or when
somebody switched it off. If it is still true, the next repair confirms it again. What a person switched off stays off.

## A rule

Offered when the lesson was proven in two projects, its words were tried on both sides of the repair, and nothing objected. An
administrator agrees or refuses, which is in the audit log. ForgeOps never does that by itself.

## Does it help?

From what is stored anyway: how many plans ran at the first attempt, and how many repairs the others took, with and without
lessons. Failures that are not about files, such as Docker not running, do not count. Projects differ, so this shows a
direction and is no proof. For a fair comparison a plan can be made without lessons (`lessons: false`), and
`scripts/measure-lessons.py` runs the same projects both ways.

## Left out

A model of our own (thousands of examples are missing), and ForgeOps changing its own code.
