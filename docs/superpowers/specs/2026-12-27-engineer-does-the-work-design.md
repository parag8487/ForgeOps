# The engineer does the work

Date: 2026-12-27. Asked for by the user: "he can click and do all the things by himself", visibly, faster than a person,
"and if it gets any error it can think and solve that too, and do everything like a senior DevOps engineer".

## What it is

The user says in the chat what they want. The engineer answers with a **job**: a goal and the steps to it. ForgeOps carries
the steps out one after another, shows each of them on the page it belongs to, waits for what takes time, and solves what goes
wrong. The model is asked once for the whole job, and once more for each error nobody has a ready answer to.

A model that looks at the screen and clicks would need seconds and a request for every click, and could press the wrong
button. So the model only chooses. What a choice does is written here, in code.

## Decisions

1. **A closed catalogue** (`engineer/catalogue.py`, `engineer/abilities/`). Each entry has a name, what it is for, the words it
   takes, what it needs (a project, the agent, an account), how careful one has to be, and a function that says what to do _now_.
2. **The function looks before it speaks.** It reads how things stand and answers with one of: call this, wait, the user has to
   do this, ask this, done, cannot. It is asked again after every call. So a job survives a reload, a lost answer and a restart,
   and a thing that is already so is not done twice.
3. **The browser makes the calls**, with the user's own rights, to the same endpoints a click uses. Rules, approvals and the
   audit trail are the same. The engineer can do nothing the user could not. The server never acts in the user's name by itself.
4. **A job is a row** (`engineer_jobs`, schema 0046): goal, steps, where it is, what was tried. One tab drives it; the others watch.
5. **Three degrees of care.**
   - _free_: goes at once when the user asked for it. Opens, reads, adds; overwrites and costs nothing.
   - _yes_: one press on Start for the whole job, which lists its steps.
   - _alone_: its own press when its turn comes, whatever was agreed before: deleting for good, going live in production,
     switching a protection off. Costs in AWS and approvals stay on their own pages, and the job waits for the user there.
     A model can be fooled by text inside a project, so what is more than free is never done on the model's word alone.
6. **Real secrets are typed by the user.** The engineer opens the field and waits until the value is there. What looks like a
   secret in the chat is taken out before the model sees it.
7. **Errors** (`engineer/solving.py`). First what is known, without a model: an agent that is not connected, an account that is
   missing, a provider that is busy, something that exists already. Then the model, which gets the error, the state of
   everything and what was tried, and answers with the cause and new steps. The same thing is never tried twice in the same
   way. New steps that go further than what was agreed are put to the user first. After five errors it stops and says what is
   left to do. It never deletes anything and never switches a protection off to get rid of an error.
8. **It is done when it is so.** A deployment is done when the run has seen it answer, not when a call came back.
9. **Shown by a hand** (`features/engineer/job/hand.ts`, `Stage.tsx`): the screen glows blue, and one mouse stays on it for the
   whole job. It goes through the menu, presses buttons and types letter by letter, slow enough to follow and still faster than
   a person. It is drawn over the page and changes nothing in it, so a form of the user's is never touched. Short calls are made
   when their button is pressed; what takes long is begun at once. When the user clicks or types on the page, the job holds
   still for a moment. Switched off, everything goes at full speed.
10. **Connecting the computer is one command to copy.** The card shows it whole: the code, the address, the project and the
    folder. The browser makes the code and renews it before it runs out (`features/agent/pairing-code.ts`), and it is never
    stored or given to the model. `forgeops-agent run` is not offered: it goes on with the project it served last.

## Kept honest by tests

- Every endpoint that changes something is either reached by the catalogue or stands in a list with the reason why not.
- Every place the hand points at exists in the website's source.
- Everything irreversible is _alone_.

## Not in this step

Going on while no page is open, undo, saved jobs, and a page with the history. The row in the database is made for them.
