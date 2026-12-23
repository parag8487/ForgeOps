# AWS, from the first question to the bill

Status: **built** (2026-12-23), and proven against a simulated AWS with the real OpenTofu, the real AWS provider, Docker, an
image registry and the pages in a browser. It has not been used with a real AWS account yet. "How it is proven" says what
that leaves open.

## What was there

The engineer could choose AWS and write OpenTofu, and the agent could apply it. Around that, everything a person needs was
missing:

- No way to connect an account. Credentials had to be in the shell that started the agent.
- An OpenTofu step was approved **before** anybody saw what it would create or cost: one operation planned and applied.
- No image registry, so only what needs no image of its own could be deployed.
- The state was a file in the project folder. Lose the folder, and nothing can be changed or removed any more.
- "Applied" meant that OpenTofu ended without an error, not that the service answers.
- Nothing afterwards: no page to come back to, no new version, no way back, no costs, no way to take it down.

## Decisions

**The agent talks to AWS, not the server.** It runs where the project is, so it can use a login that is already on that
computer and nothing has to be stored. Everything it may do is a named, signed, policy-checked operation.

**OpenTofu, not Terraform.** Both read the same files and use the same providers. Terraform's licence (BUSL) forbids
offering it in a product that competes with HashiCorp's own, and ForgeOps is meant to be sold. OpenTofu is free software
under the Linux Foundation. The agent fetches a fixed version of it for its own use and installs it only when its checksum
is the known one, so nobody has to install anything. A `tofu` or `terraform` that is on the computer already is used when it
is 1.11 or newer.

**The region is the account's, never a constant.** It is the one the login names. When the login names none, ForgeOps
suggests the region that most of the account's resources are in, or else the one that answers fastest from this computer, and
shows for each region what the same container costs there. The user chooses.

**Two steps instead of one: work it out, then do it.** `iac.plan` changes nothing. It checks the module, builds the
images, runs the plan, prices it, and reports. The person sees every resource and the monthly cost and says yes to
exactly that: `iac.apply` carries the digest of the saved plan and refuses any other. Who agreed, and to what, is
recorded.

**Some plans need nobody.** One that changes nothing is only used to look whether everything runs. One that only puts a
new version in place, so that nothing but a task definition and its service, a function or files change, and costs no
more, goes on by itself, unless the environment asks for a confirmation. Everything else waits, in automatic mode too.

**Prices come from AWS, not from the model.** The engineer is given AWS's prices for the region of the account to choose
with. What is agreed to is priced by plain code from the plan and the same price list. What depends on use is listed with its
unit price, and a resource without a known price is named instead of being passed over.

**ForgeOps keeps no template for AWS.** The engineer gets what a senior knows about trade-offs, the facts of the account,
and the names of the inputs ForgeOps provides. The files are its own work.

**The state belongs to the user.** One private, versioned, encrypted bucket in their account, made when they ask for it,
with S3's own locking. There is one state for each module in each environment.

**No secret in the state.** Values go to Parameter Store, encrypted, before anything is created, and the files refer to them
by name. A password that only the module needs is an ephemeral value and a write-only argument, which OpenTofu does not
write down.

**Nothing that costs money can be forgotten.** An environment or a project with something in AWS cannot be deleted before
that is taken down, and an environment cannot be moved to another region while something of it runs in the old one. A
deployment that stopped half way counts as something that costs money.

## Connecting an account

| Way                     | What happens                                                                     | What ForgeOps keeps                                                             |
| ----------------------- | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| Browser                 | `aws login` opens AWS's own page on the agent's computer (AWS CLI 2.32 or newer) | nothing but the way                                                             |
| A login on the computer | any profile: SSO, an assumed role, a key, a credential program                   | its name                                                                        |
| Access key              | typed into the page                                                              | the secret half, sealed with AES-256-GCM, opened only while a command is signed |

A profile and a key can take on a role in somebody else's account, with an external ID.

A login is tried before it is kept, and is bound to the account it was tried with: a profile that later points somewhere else
is refused. Credentials that last a quarter of an hour, as those of `aws login` do, are renewed while OpenTofu works: the
agent lends it a login over a loopback address with a token of its own, so none is ever in a file or an environment.

Then ForgeOps looks at the account: who this is, whether it is the root user, which regions may be used, how far away they
are and what they cost, what is in all of them (AWS Resource Explorer), domains, networks, clusters and databases, what the
login would be refused, and the prices of the usual building blocks. What the login may not read is named. The engineer gets
these facts without the account's number and without who signed in.

## What ForgeOps does around a module

The full text is `HOW_IT_IS_DONE` in `backend/src/core/aws_module.py`. The engineer plans with it, the writer writes with it,
and `module_problems` checks the result against it before anybody is asked for anything: a backend that would forget what it
made, a fixed region, credentials in a file, an image or a value nobody reads, a size Fargate does not have, a program that
would run on the user's computer.

- Inputs: `name`, `environment`, `region`, `secrets_path`, and `image_<name>` for each image.
- Images are built for the processor they will run on, named by their content, and kept in the account's own registry, the
  last twenty of each.
- Websites are uploaded after the module is applied, with the right caching, and CloudFront is cleared.
- Everything carries the tags `forgeops-project` and `forgeops-environment`, so its costs can be told apart.

## From the first question to the bill

1. **Questions.** AWS is a place to run like the others. The engineer knows the account and the prices, and says what each
   answer costs.
2. **Files, prompt, writing**: as everywhere else.
3. **Place.** The first time a plan needs AWS, the page asks for the account and the region, makes the bucket, installs
   OpenTofu and says when Docker is not running. Each is one button.
4. **Work it out.** What is new, changed, replaced or deleted, the price of each, the total, and the total when it has scaled
   to its limit. Deleting something that stores data is said in red.
5. **Yes.** Images go to the registry, values to Parameter Store, the saved plan is applied.
6. **Watch.** Services, virtual machines, databases, functions and distributions are followed until they are steady and the
   address answers. AWS's own fall-back to the previous version is recognised as the failure it is. What went wrong is
   reported with the events, the exit code and the last lines of the log, and goes to the same repair as everywhere.

## Afterwards

`/deployments` shows what runs in every environment of every project and what it costs together. The page of one deployment
serves containers on the user's computer, Compose stacks and clusters as well. From there:

- how each part is doing now, how busy it was in two weeks, and its log;
- deploy the current code, restart, pause, start again;
- go back to any earlier version that worked: its images are started again and nothing is built;
- say in one's own words what should be different, or ask the engineer what it would do. The ideas come with what they save,
  argued from the load and the bill. The chosen ones are written, planned, priced and agreed to like anything else;
- what it really cost by month and service (AWS charges one cent for that answer);
- the whole history with who did what and what they agreed to;
- take it down, after typing the environment's name and after seeing what is deleted.

Somebody keeps looking when nobody does. Every five minutes the watchman asks the agent how each deployment in AWS is doing.
What is out of order twice in a row becomes an incident with its log, its owner is told, and the engineer can work on it
like on any failure. When it works again, the incident closes. It says nothing about something that was paused, about a
deployment on its way, or about a login that has run out.

Promoting an environment to the next one carries on the very images that were tested, when both share a registry.

## How it is proven

- `agent/internal/executor/pretend_aws_test.go` takes a small shop from an empty account to an empty account: priced (checked
  by hand against AWS's list), made, a changed secret, a new version, a version that does not start, back, paused, resumed,
  deleted. It runs in CI (`agent-aws`).
- `frontend/e2e/aws.spec.ts` does the same by clicking, with the server, the agent and the browser. It is started by hand;
  its first lines say how.
- AWS is played by `scripts/ci/pretend_aws.py`: moto keeps the resources, and the containers of an ECS service really run.

What only a real account can show: the browser sign-in, how long AWS takes, quotas and service activation of new accounts,
CloudFront and certificates, and the figures of the bill.

## Left for later

- Google Cloud and Azure go through OpenTofu without any of this: no connection, no prices, no watching.
- Fargate Spot, Savings Plans and Compute Optimizer are known to the engineer and not to the price calculation, which takes
  the ordinary price.
- A pipeline can test and build. It should not apply the module beside ForgeOps.
