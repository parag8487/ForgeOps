# Connecting an agent

The agent runs next to your code. It reads the project, writes the approved files into it, runs Docker, kubectl, Helm and
OpenTofu on your computer, and works in your AWS account. This is how to get one connected, on Windows, macOS or Linux.

**The screen is the source of truth.** Open **Settings, Your computers** (or **Getting started**) in ForgeOps, pick your project, and it
prints every command below already filled in for your platform and shell, including the `--backend` value, which it works
out from the installation you are looking at. A copy button is next to each one. Everything here is the same thing written
down.

The page offers the release that belongs to your version of ForgeOps (`AGENT_RELEASE_TAG`, `v0.3.0` at the moment), and setup
brings it along with an update. **Replace an agent before `v0.3.0`** the same way you installed it: it does not renew its
certificate, so it stops after a day and has to be connected again each time. One before `v0.2.0` cannot deliver a plan at all. To try a change to the agent itself, build it from this repository; it needs Go 1.26:

```sh
cd agent && go build -o forgeops-agent ./cmd/agent
```

On Windows name the result `forgeops-agent.exe`. Put it where step 2 would put it, and go on with step 3.

## 1. Download the agent

Take the archive for your platform from the release the page links to. Both architectures are offered, because a browser
cannot tell reliably which one you are on:

| Platform | Intel/AMD                                      | Apple Silicon / ARM                            |
| :------- | :--------------------------------------------- | :--------------------------------------------- |
| Windows  | `forgeops-agent_<version>_windows_amd64.zip`   | `forgeops-agent_<version>_windows_arm64.zip`   |
| macOS    | `forgeops-agent_<version>_darwin_amd64.tar.gz` | `forgeops-agent_<version>_darwin_arm64.tar.gz` |
| Linux    | `forgeops-agent_<version>_linux_amd64.tar.gz`  | `forgeops-agent_<version>_linux_arm64.tar.gz`  |

Compare the archive with `checksums.txt` of the release. What the release pipeline builds is also signed keyless with Cosign
and has a CycloneDX SBOM. `make verify-release` in the
[README](../README.md#verifying-a-release) checks both without needing a shared secret.

If the page says that this installation offers no download, `AGENT_RELEASE_TAG` is empty. Set it, or build the agent as
above.

## 2. Put it on your PATH

One command, so that `forgeops-agent` works from any directory afterwards. Copy it from the page. It looks for the newest
archive for this computer in the current folder and in your Downloads folder, unpacks it into a temporary folder, and installs the
binary:

- **Windows**: into `%LOCALAPPDATA%\Programs\ForgeOps`, and it adds that folder to your own PATH, both for shells you open
  later and for the one you are in. No administrator is needed. A running agent is stopped first, because Windows does not
  let anybody overwrite a program that runs.
- **macOS and Linux**: into `/usr/local/bin`, with `sudo install -m 0755`, which sets the mode in the same step. On a Mac it also
  takes off the mark that macOS puts on everything a browser downloaded (`xattr -cr`, on the unpacked copy only). Without that,
  macOS refuses a program that Apple has not signed. Ours is signed with Cosign instead, and you can
  [check that](../README.md#verifying-a-release) before you run the command.

Check it:

```sh
forgeops-agent version
```

If Windows says that the name is "not recognized", open a new terminal first, since PATH is read when a shell starts.

## 3. Connect

Make a pairing code on the page, which needs the developer or administrator role, and run the one command it prints. It
names your project and its folder:

```sh
forgeops-agent connect --code <code> --backend <url> --project <id> --workspace <folder>
```

It does three things and says so as it goes:

```
Backend:   ws://localhost:18000/api/v1/ws/agent (from --backend)
Workspace: C:\Users\you\my-project

[1/3] pair   device 01JB…, credentials in keychain
[2/3] scan   scanning codebase and submitting index to backend...
[2/3] scan   indexed 412 file(s), 1980 chunk(s), 37 dependency edge(s), 0 redaction(s)
[3/3] run    holding the session open for project …; press Ctrl+C to stop
```

A line `no vectors were written: …` after the scan is normal. Vectors need a model for embeddings, which is off by
default, and nothing you see depends on them except the list of functions on the project's page.

It stays running. That is deliberate: files, builds and deployments are carried out by a live agent, so closing the
terminal stops them.

### Staying connected

The page offers to **start the agent whenever you sign in to this computer** (`--start-with-computer` in the command). It runs
without a window then, and nothing has to be done again. It uses what each system has for that, and needs no administrator:

| System  | Where it is written                               | Turned off                                                 |
| :------ | :------------------------------------------------ | :--------------------------------------------------------- |
| Windows | your own startup programs                         | `forgeops-agent autostart off`, or Settings, Apps, Startup |
| macOS   | `~/Library/LaunchAgents/dev.forgeops.agent.plist` | `forgeops-agent autostart off`                             |
| Linux   | `~/.config/systemd/user/forgeops-agent.service`   | `forgeops-agent autostart off`                             |

`forgeops-agent autostart status` says how it is. `forgeops-agent run --background` starts it without a window now, and what it says
goes into `agent.log` in its [state folder](#where-the-credential-lives). One agent runs on a computer: a second start says that it
is not needed, and a new `connect` asks the one that runs to make way.

Its certificate lives for a week, and the agent renews it after a quarter of that, whenever it is connected. A computer that was
away for longer needs a new command from the page.

The individual verbs all still work, and `connect` gains no authority they do not have: `pair`, `scan`, `run` and `watch`
do exactly what they did before.

### About the code's five minutes

A pairing code has six characters, works once and expires after five minutes. The page shows a live countdown and
offers a new one when it runs out. Do steps 1 and 2 **before** you make a code, and five minutes are more than enough.

### One agent, one project

A device certificate is made for one project, so an agent serves one project at a time.

- **To go on with another project, press one button.** When your computer is connected, the page **Your computers** offers "Use it
  for this project", and the engineer asks the same when it needs your computer. The agent pairs with the other project by itself,
  and its earlier certificate ends.
- **Only you can do that** with a computer you connected. The agent looks at the folder itself and refuses a whole disk, the folders
  of the system, a home folder, and every place where keys are kept, such as `.ssh`. It does nothing while a deployment runs on it.
  With `AGENT_STAY_WITH_PROJECT=true` in its environment it refuses every hand-over.
- **The command of the other project** does the same from the terminal. A code that does not work leaves the earlier pairing as it
  was.
- **For two projects at once**, start a second agent with its own state folder in `AGENT_STATE_DIR`, which keeps its own
  credential.

Without either, `connect` refuses a second code on a computer that is paired already, and says so before the code is used.

## What it needs on your computer

Nothing for connecting and reading. For the rest, what a plan delivers with:

| For                                  | Needed                                                                                                                                                         |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Containers, Compose, building images | Docker, running                                                                                                                                                |
| Kubernetes                           | `kubectl` with a cluster in its configuration; `helm` for a chart                                                                                              |
| Checking files                       | `docker compose`, `kubectl`, `helm`, `tofu`, `yamllint` and `trivy`, where they are installed. A missing one is reported as missing and never counts as passed |
| Cloud infrastructure                 | Nothing. The agent fetches OpenTofu 1.12.5 after you ask for it and checks its checksum; there is none for Windows on ARM                                      |
| Signing in to AWS in the browser     | The AWS CLI 2.32 or newer. Without it, a profile that is already on the computer or an access key works                                                        |

## The two ports, and why you only ever type one

An agent talks to ForgeOps over **two** connections, and they have different authentication rules:

|                  | where                               | authenticated by                              |
| ---------------- | ----------------------------------- | --------------------------------------------- |
| pairing          | the ordinary API port, e.g. `18000` | nothing — it is the one unauthenticated route |
| session and scan | the agent listener, e.g. `18443`    | a client certificate **and** a device token   |

Pairing cannot require a certificate, because pairing is where the agent is _issued_ one. The session must require it,
because that is what authorises a command to write to your disk. Requiring a client certificate is a property of a
listener rather than of a route, so they are two listeners.

**You only type the first.** The pairing response carries the CA bundle _and_ the address of the second, so the agent
learns where to hold its session from the backend that just certified it. If your `--backend` names the ordinary port,
everything below works with nothing else configured.

`docker compose ps backend-agent` should show that listener published:

```
forgeops-backend-agent-1   Up (healthy)   127.0.0.1:18443->8443/tcp
```

`AGENT_TLS_HOST_PORT` moves the host side of that mapping. The setup script uses 18443, or the next free port; a `.env`
made by `make init-env` says 8443. If the listener is missing, nothing can be carried out: the agent pairs, and then its
change sets stay `applying`.

## Checking that a change set can actually reach you

`forgeops-agent doctor` answers this before you spend a code, and it answers it by completing a real handshake rather than
by reading configuration:

```
✓ Credential store: keychain, and a device credential fits
✓ Pairing: device eb85ecea-… (credentials: keychain)
  client certificate expires 2026-09-03T02:30:49Z
  session endpoint: wss://localhost:18443/api/v1/ws/agent — stated by the backend at pairing
✓ Session trust: verified against the CA bundle stored at pairing
  issuer: ForgeOps Internal Device CA
  CA expires 2036-08-18T03:01:06Z
```

Three things are worth reading there. The endpoint is **stated by the backend**, not guessed. The trust source is the CA
you were issued at pairing, not your machine's trust store, which has never heard of this CA and does not need to. And the
tick means that a TLS 1.3 handshake completed against that port with your device certificate presented.

The certificate is short on purpose. It is valid for a day, and the running agent renews it by itself some hours before
that. An agent that was switched off for longer has to be paired again.

If the handshake cannot be made, it says so and does not proceed:

```
✗ Session trust: cannot verify the backend's listener
  verifying against: the CA bundle stored at pairing
  dial tcp [::1]:18443: connectex: No connection could be made…
```

There is no flag to skip that verification, on any platform. The certificate _is_ the authentication for this connection;
an unverified channel to it is not a degraded version of the feature.

A connection that breaks is made again by itself, after one second at first and at most a minute later. Results that
could not be sent wait in a journal on the disk and are sent then.

## What an applied change set does to your files

When a change set is approved, or needs nobody's approval, the running agent:

1. checks the pre-image: it hashes each file it is about to overwrite and **aborts the whole set** if any hash disagrees
   with what the change set was built against, so a file you edited meanwhile is never silently clobbered;
2. takes a backup of every file it overwrites, under `.forgeops-rollback/backups/<UTC timestamp>/` in the project, with
   the same path the file has;
3. writes the new contents, each file through a temporary one that is renamed into place;
4. reports the result, which moves the change set `applying → applied`.

If a write fails partway, it restores what it had already changed from those backups, and the change set becomes
**`rolled_back`**. That is a different state from `reverted`, which is what you get when you deliberately reverse an
applied change on the Approvals page. `rolled_back` means your working tree is as it was; `reverted` means somebody undid
something that had succeeded. Reversing works once per change set, for 30 days.

The scan never reads `.forgeops-rollback`, and ForgeOps does not publish it to GitHub. Add it to your `.gitignore` if you
commit by hand.

### On Windows

Paths in a change set travel in POSIX form and are materialised natively, so `deploy/Dockerfile` becomes
`deploy\Dockerfile` and any missing directory is created.

One thing to know if you are preparing fixture files by hand: **PowerShell's `Set-Content -Encoding utf8` writes a
byte-order mark**, which changes the file's hash. Step 1 above will then correctly refuse the apply. Use
`[System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))` if you need exact bytes.

File permissions are not carried. A change set records no mode, and the agent's owner-only checks are skipped on Windows
deliberately: NTFS ACLs are not POSIX `0600`, and reporting a synthetic `0666` as if it meant something would be worse
than saying nothing.

### On Linux

Written files take the default `0644` and directories `0755`. If the agent runs as a different user from the one that owns
the checkout, an apply fails while creating its temporary file rather than while writing the target, because it needs to
_create_ in that directory:

```
create temp for Dockerfile: open /workspace/.forgeops-206260492: permission denied
```

The agent reports that as a rollback, so nothing is half-written. Fix it by giving the agent's user write access to the
directory (`chmod a+rwX`), not by running the agent as root.

## Where `--backend` comes from

The agent will not guess a backend URL. A device token is a bearer credential, so an agent that invented a host could hand
one to whatever answered. It looks in three places, first hit wins:

1. `--backend` on the command line
2. the `AGENT_BACKEND_WSS_URL` environment variable
3. `BACKEND_PORT` in a `.env` file in the current directory or up to four directories above it

The third is for developers running the agent from the repository that started the stack: it needs no flag at all. A value
found that way must be **loopback**, so a file cannot point your agent at somebody else's machine. An explicit flag may
name any host, because you typed it.

Whichever answered is printed, so you can always see which host is being dialled. If none of the three has a value, the
error names all three and points at the page, which knows.

## When something is wrong

```sh
forgeops-agent doctor
```

It reports the installed copies of the agent, Docker, Kubernetes, OpenTofu, the pairing state, and, the one worth reading
before you spend a code, **the credential store and whether a device credential will fit in it**. That check performs a
real trial write, so it is a fact about your machine rather than an assumption. If it says that the store cannot hold a
credential, set `AGENT_CREDENTIAL_STORE=file` and the agent keeps the credential in a `0600` file under its state
directory instead.

It counts a missing OpenTofu as a problem to solve. For deploying it is none: the pages offer to install it when a plan
needs it.

### Common answers

**"unauthenticated", or 401.** The server does not know this agent. Since `v0.3.0` that means one of three things: the computer was
removed on the page, it was away for more than a week, or the installation was set up anew. A new command from the page helps in all
three. In earlier versions it also came after a day, and on computers where ForgeOps uses other ports than usual.

**"this computer was away for too long".** Its certificate ran out. Copy the command from the page once more.

**"an agent runs on this computer already".** Nothing is wrong. It was started with the computer, or in another window.

**"connect: --code is required".** Make one on the page. Codes are shown once and stored only as an HMAC, so there is no
way to show one again.

**"the pairing code is not valid: issue a new code and try again".** It expired, or it was already used. Make another; the
page has a button.

**"this agent is already paired to project …".** See [One agent, one project](#one-agent-one-project). Your code was not
used.

**"stored credentials are incomplete".** A device token exists with no certificate beside it, which happens if the state
directory was cleared while the OS keychain entry survived. Run `forgeops-agent pair --wipe` and pair again.

**"operation is not in the closed catalogue".** The agent is older than this ForgeOps. See the top of this page.

**Pairing failed and you are not sure whether a device was created.** The agent checks that it can store a credential
_before_ it spends the code, and if a write fails anyway it surrenders the device so the backend is not left holding one.
If both fail, the error says that the device may still be active and names it, so it can be revoked on the page Your computers.

## Keeping the index fresh

**A project from GitHub needs nothing more.** Once the agent is connected, ForgeOps copies the repository to the folder that was
chosen when the project was added, reads it and shows the score. The Deploy, Readiness and project pages say how far that is, and
why when it does not work. A copy that is there already is used as it is, and a folder with something else in it is not touched.

`connect` indexes once at the start. After that, press **Read the project again** on the Readiness page or in the first
step of a deployment, and the connected agent reads everything anew. To index while you edit:

```sh
forgeops-agent watch --project <id>
```

Or once, on demand:

```sh
forgeops-agent scan --project <id>
```

A scan leaves out `.git`, `node_modules`, `.pytest_cache`, `.ruff_cache` and `.forgeops-rollback`, and files that are
binary or larger than 1 MB, and what the `.gitignore` files of your project leave out. It never opens `.env` files (`.env.example` it does), `.pem` files or anything in `~/.ssh` and
`~/.aws`, and it lists what it left out. Secrets in the files it does read are replaced before anything leaves the computer.

## Where the credential lives

Split by what is actually secret:

- the device token, the envelope key and the client **private** key go in the OS credential store: Windows Credential
  Manager, macOS Keychain, or libsecret;
- the client certificate, the CA bundle, the pinned policy bundle and the names of the project and its folder go in a
  `0600` file beside it, because a certificate is published to any peer that completes a handshake and the policy bundle
  is served by the backend to every device pinned to that digest.

The split is not cosmetic. Windows Credential Manager refuses anything over 2560 bytes, and the whole set is ten times
that.

`forgeops-agent pair --wipe` removes both halves and needs no backend, so it works when you cannot reach one.

## Removing it

```sh
forgeops-agent uninstall --dry-run
forgeops-agent uninstall
```

The first shows what would go, the second stops running agents, deletes every installed copy and takes the folder off your
PATH. The credential stays unless you add `--wipe-credentials`. **Uninstall All ForgeOps Agents** on the page does the
other half: it revokes the devices, so that nothing with their credentials can connect any more, and does not touch the
program on your computer.
