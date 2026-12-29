# multirepo — Spec Kit workspace orchestration

Orchestrate spec-driven development across a **multirepo workspace**: one
**central specs repository** owns the feature specs, and implementation is
dispatched headlessly to each **member repository** (Lambda, Glue, SQS, Step
Functions, …) in dependency order.

This is a Spec Kit extension package (Route B): it uses only stable extension
surfaces — an extension (agent commands + hooks), a custom workflow step, and
a workflow definition — without modifying the Spec Kit core.

> 📖 **New here?** Follow the [tutorial](docs/tutorial.md) — it builds a
> three-repository workspace from scratch and takes a feature through
> split, dispatch, failure, and resume.

## How it works

```
central specs repo                    member repos
┌───────────────────────────┐        ┌──────────────────┐
│ specs/001-feature/        │        │ repo-s3          │
│   spec.md  plan.md        │  wave  │  .specify/       │
│   tasks.md (orchestration)│ ─────► │  agent runs the  │
│   tasks/s3.md             │        │  implement slice │
│   tasks/lambda.md         │        ├──────────────────┤
│ .specify/workspace.yml    │  wave  │ repo-lambda      │
│   members + depends_on    │ ─────► │  (depends on s3) │
└───────────────────────────┘        └──────────────────┘
```

1. Spec, plan, and tasks are produced in the central repo with the standard
   Spec Kit commands.
2. `/speckit.multirepo.tasks` splits `tasks.md` into `tasks/<member>.md`
   files and rewrites the root `tasks.md` as an orchestration page.
3. `specify workflow run multirepo` dispatches `speckit.multirepo.implement`
   to each member with a participating task file, in topological waves
   computed from `workspace.yml`. Each member's agent runs with its own repo
   as the working directory and the central feature directory exported via
   `SPECIFY_FEATURE_DIRECTORY`.
4. After each member's agent finishes, the step runs the `## Verification`
   commands of its task file in the member repo: the member is done only if
   every exit code matches (optionally re-dispatching the agent with the
   failure log, `verify_retries`). Contract-check members verify cross-repo
   contracts after their producers. The orchestration page's Status column
   follows along (`dispatched → verified | incomplete | failed`; `incomplete`:
   every check passed but the task file still has open `- [ ]` tasks).
5. The workflow's gates keep a human in the loop (the review gate shows the
   verification report); `workflow resume` picks up after a member failure,
   skipping members whose task files are fully checked off and whose checks
   pass.

## Install

Requirements: **Spec Kit ≥ 1.1.0** (`specify --version` to check), member
repos initialized with `specify init --integration <agent>`.

1.1.0 is required because installing the custom workflow step needs
`specify workflow step add --dev/--from` (introduced in Spec Kit 1.1.0).
Upgrade with `specify self upgrade` (uv-tool and pipx installs are upgraded
automatically; `--dry-run` previews first). On Spec Kit 1.0.x, the
extension and workflows still install, but the step has to be copied by
hand: `cp -R step/multirepo_implement <central>/.specify/workflows/steps/multirepo-implement`.

### From a GitHub release (no clone needed)

In each **member repository**:

```sh
specify extension add multirepo --from \
  https://github.com/joaopaschuino/speckit-multirepo/archive/refs/tags/v1.2.0.zip
```

In the **central specs repository**, the two commands above plus:

```sh
specify workflow step add multirepo-implement --from \
  https://github.com/joaopaschuino/speckit-multirepo/releases/download/v1.2.0/step-multirepo-implement-v1.2.0.zip
specify workflow add multirepo --from \
  https://raw.githubusercontent.com/joaopaschuino/speckit-multirepo/v1.2.0/workflow/multirepo/workflow.yml
specify workflow add multirepo-check --from \
  https://raw.githubusercontent.com/joaopaschuino/speckit-multirepo/v1.2.0/workflow/multirepo-check/workflow.yml
specify workflow add multirepo-bootstrap --from \
  https://raw.githubusercontent.com/joaopaschuino/speckit-multirepo/v1.2.0/workflow/multirepo-bootstrap/workflow.yml
```

(The step install asks an interactive trust confirmation before downloading —
default-deny; answer `yes`.)

### From a clone

```sh
./install.sh central /path/to/central-repo                     # local (--dev) mode
./install.sh member  /path/to/member-repo --release v1.2.0     # published release
./install.sh member  /path/to/member-repo --release vX.Y.Z-beta.N  # beta built from develop
```

Use `--release vX.Y.Z` with any [published release](https://github.com/joaopaschuino/speckit-multirepo/releases),
or `--release vX.Y.Z-beta.N` with a beta (every push to `develop` that passes CI
publishes one; the five most recent are kept).

`install.sh` runs, respectively:

```sh
specify extension add <clone-dir> --dev
specify workflow step add multirepo-implement --dev <clone-dir>/step/multirepo_implement
specify workflow add <clone-dir>/workflow/multirepo --dev
specify workflow add <clone-dir>/workflow/multirepo-check --dev
specify workflow add <clone-dir>/workflow/multirepo-bootstrap --dev
```

### Upgrading an existing workspace

Re-run the same `install.sh` command you used originally — that is the
supported upgrade path. Existing components are replaced in place (the
extension and the custom step with `--force`; workflows overwrite by
default) and the member's `AGENTS.md` governance section is refreshed
idempotently. Nothing else in your repositories is touched; governance
bundles are regenerated per dispatch, so there is nothing to migrate.

```sh
./install.sh central /path/to/central-repo --release v1.2.0   # or --dev <clone-dir>
./install.sh member  /path/to/member-a --release v1.2.0
./install.sh member  /path/to/member-b --release v1.2.0

specify workflow run multirepo-check   # verify: every member should report ready
```

Read the target version's entry in the [CHANGELOG](CHANGELOG.md) first —
a release may carry an `Upgrade` section with extra steps (for example
manifest format changes).

**Coming from a 0.x release?** 0.x installed everything under the id
`multi-repo`; 1.0.0 renames the extension, workflows and step to
`multirepo`. Upgrade the central repository **and every member together** —
a member still on 0.x has no `speckit.multirepo.implement` to dispatch.
Finish or abandon paused 0.x runs first: they cannot be resumed after the
upgrade (the script warns about any it finds). Then run the same
`install.sh` commands as above; when it finds `.specify/extensions/multi-repo/`
it:

1. saves `multi-repo-config.yml` to `.specify/multirepo-migration/`;
2. installs 1.0.0 next to 0.x and checks it (on the central repository, also
   the new workflows and step);
3. only then removes the `multi-repo` extension (its `speckit.multi-repo.*`
   commands, skills and hook) and moves the saved settings to
   `multirepo-config.yml` (an already edited `multirepo-config.yml` is kept;
   the backup stays);
4. on the central repository, saves each 0.x `workflow.yml` to
   `.specify/multirepo-migration/workflows/<id>.yml` and removes the
   `multi-repo`, `multi-repo-check` and `multi-repo-bootstrap` workflows and
   the `multi-repo-implement` step. Edits you made to a 0.x workflow (e.g.
   input defaults) are not carried over; reapply them from that copy.

If the install fails or a trust prompt is declined, 0.x is left in place and
working, and re-running the script retries the upgrade.
Old runs remain under `.specify/workflows/runs/`.
Re-run `specify workflow run multirepo-check` to verify.

If your `PATH` carries a `specify` older than 1.1.0, point the script at the
right binary: `SPECIFY_BIN=/path/to/specify ./install.sh …`.

The manual equivalent, without `install.sh` (note the `--force` flags — a
plain re-add fails on an existing installation):

```sh
# central
specify extension add multirepo --from <ext-zip-url> --force
specify workflow step add multirepo-implement --from <step-zip-url> --force
specify workflow add multirepo --from <workflow-url>
specify workflow add multirepo-check --from <check-workflow-url>
specify workflow add multirepo-bootstrap --from <bootstrap-workflow-url>
# each member (plus the AGENTS.md governance section, via install.sh member)
specify extension add multirepo --from <ext-zip-url> --force
```

### Repository topologies

`workspace.yml` member `path`s are relative to the central root, so these
layouts work:

- **Sibling checkouts**: `path: ../repo-lambda` (simplest; what the tests use)
- **Git submodule of the specs repo inside each member**: point the member
  entry at the member checkout location relative to the central repo
- **Mono-repo**: the repository root is the central project and each stack
  is a member subdirectory (`path: apps/web`, `path: services/api`)

#### Mono-repo

Run `specify init` at the repository root (central: `specs/`,
`.specify/workspace.yml`) and again inside each member subdirectory
(`specify init --here --integration <agent>` in `apps/web`, …). Spec Kit
resolves the nearest `.specify/` upwards, so each member's agent runs as its
own project, with its subdirectory as the working directory:

```yaml
members:
  - id: api
    path: services/api      # Go
  - id: worker
    path: services/worker   # Python
    depends_on: [api]
  - id: web
    path: apps/web          # Next.js
    depends_on: [api]
```

What differs from separate repositories:

- **One working tree**: the feature branch created at the root covers every
  member, so the feature lands as one PR. Keep `max_concurrency: 1` —
  parallel agents share the same `.git` and would race on commits.
- **No repository boundary**: a member's agent can edit other members'
  directories. Its task slice and governance bundle scope it; review the
  feature PR per directory.
- **Root context files are inherited**: agents read `CLAUDE.md` /
  `AGENTS.md` from parent directories, so the root one reaches every
  member. Keep it stack-neutral; put stack rules in each member's
  `.specify/memory/constitution.md` or a type `constitution`.

## Workspace manifest — `.specify/workspace.yml`

```yaml
schema_version: "1.0"
workspace:
  id: my-platform
  name: "My Platform"
members:
  - id: lambda
    path: ../repo-lambda
    url: git@github.com:acme/repo-lambda.git  # optional; clone source for the bootstrap
    constitution: constitutions/lambda.md  # shared by every lambda member
    integration: claude        # optional; default: member's integration.json
    tasks_file: tasks/lambda.md  # optional; default: tasks/<id>.md
    depends_on: []               # members that must complete first
    domain: ingestion            # optional; business domain of the member
    communicates_with: [s3]      # optional; members it talks to at runtime
  - id: s3
    path: ../repo-s3
    domain: ingestion
    communicates_with: [lambda]  # bidirectional: lambda <-> s3 is allowed
```

Validation: unique slug ids, `path` must be a Spec Kit project at dispatch
time, `url` (optional) must be a non-empty string, `depends_on` must reference known members, the graph must be acyclic,
`communicates_with` must reference known members other than the member
itself, and a member's `constitution` file must exist in the central repository
(fail-fast before any dispatch). Waves are computed per feature over the
participating subset only — a member not in the feature never blocks its
dependents.

**Execution order vs. domain topology.** The manifest carries two graphs
with different meanings:

| Field | Meaning | Cycles | Affects dispatch |
|-------|---------|--------|------------------|
| `depends_on` | **Execution order** — who must finish before this member is dispatched | rejected | yes — the only input to waves and `ready: false` holds |
| `communicates_with` | **Communication topology** of the domain — which members talk to each other at runtime (API calls, events, queues) | allowed (communication is often bidirectional) | no — documentation for humans and agents |

`domain` (optional, free-form string) groups members by business domain.
For example, an order service and a payment service that call each other
are a communication cycle, while only the producer of the shared contract
has to be implemented first:

```yaml
members:
  - id: orders
    path: ../repo-orders
    domain: checkout
    communicates_with: [payments, notifications]
  - id: payments
    path: ../repo-payments
    domain: checkout
    depends_on: [orders]               # orders publishes the contract first
    communicates_with: [orders]        # payments calls back into orders
  - id: notifications
    path: ../repo-notifications
    domain: messaging                  # consumes events; never calls back
```

`specify workflow run multirepo-check` reports each member's `domain` and
`communicates_with`, plus a `topology` Mermaid diagram — one subgraph per
domain, thick arrows for `depends_on` (dependency → dependent, in dispatch
order), dotted arrows for communication (`<-.->` when both sides list each
other):

Members used by several domains (a shared bucket, an event bus, a central
auth service) get `domain: platform` (or `shared-*`): they keep their own
subgraph, and every consumer shows up as a cross-domain edge — the diagram
makes inter-domain coupling explicit.

```mermaid
flowchart LR
  subgraph d_0["checkout"]
    m_orders["orders"]
    m_payments["payments"]
  end
  subgraph d_1["messaging"]
    m_notifications["notifications"]
  end
  m_orders ==> m_payments
  m_orders <-.-> m_payments
  m_orders -.-> m_notifications
```

### Bootstrapping a fresh checkout — `url`

`url` (optional) is the git remote a member is cloned from when its `path`
does not exist yet — anything `git clone` accepts (SSH, HTTPS, `file://`,
or a local path, relative to the central root). With every member's `url`
declared, a new teammate only clones the central repository:

```sh
git clone git@github.com:acme/platform-specs.git && cd platform-specs
specify workflow run multirepo-bootstrap -i dry_run=true   # preview
specify workflow run multirepo-bootstrap                   # clone the members
specify workflow run multirepo-check                       # every member ready?
```

— or just asks the agent to configure the workspace
(`/speckit.multirepo.workspace bootstrap`), which previews, confirms, runs
the bootstrap, and points out what is still missing. The bootstrap:

- runs `git clone <url> <path>` for each member whose `path` is absent and
  that has a `url`, creating parent directories (`apps/`, `../`);
- skips members already present (re-running it is safe) and reports absent
  members without `url` (they are left alone; the run still succeeds);
- validates each `url` and `path` before running git, and refuses the clone
  otherwise: `url` must be `https://`, `http://`, `ssh://`, `file://`,
  scp-like `[user@]host:path` or a local path (no leading `-`, no other
  scheme,
  no `ext::`-style remote helpers), and the resolved `path` must stay inside
  the central repository's parent directory (`../repo-x` and `apps/web` are
  fine; `../../x` or `/etc/x` are not);
- aborts on the first failed clone with the git error (clones completed
  before it are kept). Credential prompts are disabled: authenticate through
  an SSH agent or a git credential helper;
- adds the paths of member clones that land **inside** the central
  repository (`apps/web` → `/apps/web/`) to its `.gitignore`, unless git
  already ignores them, so they are never recorded as embedded
  repositories. Sibling checkouts (`../repo-x`) and mono-repo members (no
  `url`, tracked by the central repository) are not touched.

`/speckit.multirepo.workspace` fills `url` for you: scaffolding and audit
read each member's `origin` remote — only when the member path is the top
of its own git repository, never for mono-repo subdirectories — and
`multirepo-check` reports it as `suggested_url` for members without `url`.

> **Naming tip**: member ids may be full repository names (e.g.
> `app-lambda-integracao`) — the task file then defaults to
> `tasks/app-lambda-integracao.md`, keeping every artifact
> self-describing. With several repos of the same type, repo-named ids beat
> generic ones (`lambda`, `lambda-2`).

## The workflow step — `multirepo-implement`

```yaml
- id: implement
  type: multirepo-implement
  feature: "specs/001-my-feature"   # default: active feature
  repos: [s3, lambda]               # default: members with tasks or verification
  command: speckit.multirepo.implement
  max_concurrency: 1                # per-wave parallelism (captured output)
  dispatch_timeout: 3600            # seconds, every dispatch (sequential and parallel) and every check
  verify_retries: 0                 # re-dispatches after a failed verification, with the failure log
  on_permission_denied: fail        # warn: let the agent go on after a denied tool call
  idle_warning: 300                 # seconds without output or file change before an `idle` event
  skip_completed: true              # skip members whose tasks are all [x] (and whose checks pass)
  persist_feature: false            # keep feature.json in members
  stop_on_failure: true             # halt before the next wave on failure
  dry_run: false                    # report readiness and waves, dispatch nothing
  bootstrap: false                  # clone absent members from their url instead (see Bootstrapping)
  missing: error                    # error | skip for locally-absent members
  model: ""                         # model for every dispatched agent (default: the integration's)
  dispatch: cli                     # external: caller dispatches; the step verifies
  phase: all                        # external previews: bundles or skip_completed precheck
  through_wave:                     # external only: last wave to verify (zero-based)
```

Settings are parsed strictly, both as literal values and as `{{ … }}`
expressions (workflow inputs arrive as strings): booleans accept `true`/`false`,
`yes`/`no`, `1`/`0`; integers accept digits only; `repos` accepts a list or a
comma-separated string. An unset or blank value takes the default; any other
value that does not parse fails the step before anything is dispatched — a
typo such as `-i dry_run=ture` never turns into a real run.

Output (usable in later steps / gates via `{{ steps.implement.output.* }}`):
`command` (the dispatched command), `workspace` (the workspace id),
`feature`, `waves` (list of member-id lists), `results` (per-member
`repo`, `wave`, `status` completed|failed|skipped|missing|not-ready,
`exit_code`, `tasks_file`, `attempts`, `timed_out`, `blocked`, `governance` (bundle path),
`dispatch` (external mode only), `dispatch_log` (for headless dispatch), and `verification` —
`status` verified|incomplete|failed|skipped plus each command's `exit_code`,
`expected_exit`, `status`, and log tail), `failed`, `missing`, `not_ready`,
`stopped_after_wave` (index of the wave after which a failure halted the
run, or null), `verification` (member id → verified|incomplete|failed|skipped),
`verification_summary` (one line), `verification_report` (path of the
Markdown report the review gate shows), `verification_report_html` (path
of the standalone HTML report, or empty if not written), and `members`
(the readiness report; every declared member on dry runs, with `status`, `reason`,
`integration`, `constitution`, `domain`, `communicates_with`, `participant`,
and `verify_only`). Dry runs also return `dry_run` (true) and `topology`, a
Mermaid flowchart of the workspace's domains, dependency edges, and
communication edges.

With `dispatch=external`, no agent integration is required. The step
verifies each reached member at most once per run; the caller owns
`verify_retries`. Use `phase=bundles` to get governance paths for members
that need an agent, without changing task status or the verification report.
Use `through_wave` to verify only an already-dispatched prefix of the waves.
Before launching agents, `phase=precheck` with `through_wave` checks just
that wave and reports the members `skip_completed` would skip, without
changing the status page or verification files.

Dispatch details: each member's agent CLI runs headless (`claude -p …`,
`copilot -p … --yolo`, …) with `cwd` = the member repo. Environment for every
dispatch: `SPECIFY_FEATURE_DIRECTORY=<central feature dir>` and
`SPECIFY_FEATURE_NO_PERSIST=1` (unless `persist_feature: true`). The member's
tasks file is passed as the command argument, not as an environment variable,
so concurrent waves cannot race on it — followed by the member's governance
bundle (all constitution layers assembled into one file), also as an argument.
`dispatch_timeout` bounds every dispatch, sequential (streamed) and parallel
(captured) alike: the agent's process tree is killed once it elapses — the
member is then `failed` with `timed_out: true`, so an unattended run never
hangs on one agent.

### Following a dispatch

While an agent runs, its output is appended live to
`<feature>/verification/<member>.dispatch.log`, and every member reports to
`<feature>/verification/events.jsonl` (one JSON object per line):

| Event | Meaning |
|-------|---------|
| `dispatch_started`, `dispatch_finished` | one attempt; the latter has `exit_code`, `timed_out` and, when killed for a denial, `blocked` |
| `task_done` | a task was checked off (`task`) |
| `heartbeat` | every 30 s: `elapsed` seconds, and `idle` seconds without output or file change |
| `idle` | `idle` reached `idle_warning`; nothing is killed, a long build can be silent too |
| `blocked`, `permission_denied` | the agent CLI denied a tool call (`fail` / `warn`) |
| `verification_started`, `verification_finished`, `member_finished` | objective checks and the member's result |

### Agent permissions

A headless agent cannot ask for approval: without permission flags, edits or
commands are denied and the agent may still exit 0. Grant them per
integration, preferably in an isolated environment, since this approves every
tool call:

```sh
export SPECKIT_INTEGRATION_DEVIN_EXTRA_ARGS="--permission-mode dangerous"
export SPECKIT_INTEGRATION_CLAUDE_EXTRA_ARGS="--dangerously-skip-permissions"
```

With `devin`, the first denial kills the agent and fails the member
(`blocked: true`) without retries; `on_permission_denied: warn` lets it go on.
Other agent CLIs are not detected: their members end as `incomplete`, failed
verification, or a timeout.

### Dispatch and objective verification (router / worker)

The central repository is the router and each member's agent a worker; the
router decides whether a worker is done from **exit codes, not from the
agent's report**. Every member task file ends with a `## Verification`
section (generated by `/speckit.multirepo.tasks`, preserved on re-runs):

```markdown
## Verification

- lint: `npm run lint` → exit 0
- type-check: `npx tsc --noEmit` → exit 0
- test: `npm test` → exit 0
- e2e: `npm run test:e2e` → exit 0
```

For each member, in dependency-wave order, the step:

1. sets the member's row in the orchestration page (`<feature>/tasks.md`)
   to `dispatched` and dispatches its agent (task file, governance bundle);
2. parses `## Verification` from the task file and runs every command with
   POSIX `sh`, `cwd` = the member repository, and
   `SPECIFY_FEATURE_DIRECTORY` exported — every command runs even after a
   failure, each bounded by `dispatch_timeout`, output appended to
   `<feature>/verification/<member>.log`;
3. records `verification: verified` (all exit codes as expected), `failed`,
   or `skipped` (no section / no commands, or the dispatch itself failed),
   and sets the row's Status to `verified`, `failed`, or `completed`
   (dispatched fine, nothing to verify). An agent that exits 0 but leaves
   tasks open makes the member `incomplete`, with or without checks;
4. on a failed verification with `verify_retries: N`, writes
   `<feature>/verification/<member>.feedback.md` (each failing command, its
   exit code, and output tail) and re-dispatches the agent with that file as
   a third argument — up to N more times. Default 0: fail immediately.

A member that fails verification is `failed` like a failed dispatch:
`stop_on_failure` halts before the next wave and `workflow resume` retries
it. With `skip_completed`, a fully checked-off task file is no longer taken
at its word: its checks run first, and the agent is re-dispatched (with
feedback) if they fail. The step writes `<feature>/verification/report.md`,
which the `multirepo` workflow's review gate displays, and a standalone
executive summary in `<feature>/verification/report.html`. Both reports
are refreshed when `specify workflow resume <run-id>` retries the
implementation step.

**Dispatching subsets — `ready: false`.** A task file starting with YAML
front matter

```markdown
---
ready: false
---
```

is held back (`status: not-ready`, listed in `not_ready`), even if the file
contains no tasks or verification. Its dependents are also held; the rest
of the feature dispatches. Remove the flag and re-run to dispatch the remainder.

### Cross-repo contract checks — verification-only members

Contracts between members are verified by an ordinary workspace member
whose task file has a `## Verification` section **and no task checkboxes**.
Such a member is *verification-only*: no agent is dispatched, its commands
run in its repository once the producers' wave has finished, and it only
needs its `path` to exist (a plain contracts repo works — no Spec Kit
scaffolding required). Point it at the consumer repository or at a
dedicated contracts repository and list every producer in `depends_on`:

```yaml
members:
  - id: api                         # producer
    path: ../repo-api
  - id: web                         # consumer
    path: ../repo-web
    depends_on: [api]
  - id: contract-check              # verification-only member
    path: ../repo-web               # consumer repo (or ../repo-contracts)
    tasks_file: tasks/contract-check.md
    depends_on: [api]               # every producer of the contract
```

`specs/<feature>/tasks/contract-check.md` (generated by
`/speckit.multirepo.tasks` when the feature has contracts between members):

```markdown
# Contract check — 001-orders

Producers: api · Consumer: web · Contracts: `contracts/` (feature directory)

## Verification

- schema-diff: `npx @openapitools/openapi-diff "$SPECIFY_FEATURE_DIRECTORY/contracts/openapi.yaml" ../repo-api/openapi.yaml` → exit 0
- consumer-contract: `npm run test:pact -- --pact-dir "$SPECIFY_FEATURE_DIRECTORY/contracts/pacts"` → exit 0
```

Waves: `[api]`, then `[web, contract-check]` — the contract is checked
against what the producer actually built, and a break fails the run like
any other member (resume after fixing the producer).

## Constitutions

Governance lives in the central repository and is consumed live at dispatch
time — one source of truth, no copies to synchronize. The orchestrator reads
every layer that exists, assembles it into a **governance bundle**, and hands
the bundle to the member's agent; when layers conflict, **the most
restrictive rule wins** (each layer narrows the one above, never loosens it):

1. **Workspace** — `central/.specify/memory/constitution.md`: rules true for
   the whole platform (edited with `/speckit.constitution` in the central
   repo, as in any Spec Kit project)
2. **Member/type** — a shared file declared per member in `workspace.yml`
   (`constitution: constitutions/lambda.md`). Keep it next to the manifest —
   for example `central/constitutions/{lambda,glue,sqs,step-functions}.md` —
   and put in it only rules true for the whole type (runtime, naming,
   mandatory checks). Several members of the same type point at the same
   file, so ten Lambda repos read one Lambda constitution
3. **Local** — `member/.specify/memory/constitution.md`: repo-specific
   exceptions only

At dispatch time the orchestrator validates every configured constitution
file (a missing or unreadable file fails the run, with the path in the
error), embeds all three layers in `<feature>/governance/<member>.md`, and
passes that bundle's absolute path to the member's command — so the agent
reads one authoritative file instead of resolving layer paths itself, and
the bundle doubles as an audit record of exactly which rules each member
received. A layer that is still the unmodified `specify init` template is
reported as absent, so placeholder text never reaches a dispatched agent as
if it were governance. Later steps of the member's completion report name
which layers applied and any rule that overrode a task.

Members also carry a persistent pointer in their `AGENTS.md` (written by
`install.sh member`, idempotent) naming the three layers and the
most-restrictive-wins rule — the channel that keeps free-form edits, which
bypass the implement command entirely, subject to governance.

Resume semantics: the engine re-executes the step from the top on
`workflow resume`. That is safe because re-dispatching a member whose tasks
are complete is a no-op for the agent, and `skip_completed` avoids even that
dispatch. Bundles are regenerated on every dispatch, so a resumed member
always receives the current rules.

## Usage walkthrough

```sh
# central repo — usual SDD cycle for the feature
/speckit.specify <description>     # gate: approve
/speckit.plan <description>        # gate: approve
/speckit.tasks <description>

# split tasks across members (also offered automatically by the after_tasks hook)
/speckit.multirepo.tasks

# implementation + validation from the agent chat (pre-flight, dispatch,
# verification, gates relayed in the chat, link to the step's HTML report)
/speckit-multirepo-orchestrate specs/001-my-feature        # or: … --auto

# or drive the workflow from the terminal (interactive gates)
specify workflow run multirepo -i feature=specs/001-my-feature

# or fully non-interactive (CI): pre-approve the gates via inputs
specify workflow run multirepo \
  -i feature=specs/001-my-feature -i confirm=approve -i review=approve --json

# a member failed? fix it, then:
specify workflow resume <run-id>
```

Inside a member repo, `/speckit.multirepo.implement` also works standalone
(interactively) — it resolves the feature via `SPECIFY_FEATURE_DIRECTORY` or
the member's persisted `feature.json`, and the member's task file via
argument, `SPECKIT_MULTI_REPO_TASKS_FILE`, or the extension config.

## Orchestrating from the agent chat — `speckit-multirepo-orchestrate`

`speckit-multirepo-orchestrate` is the chat entry point for implementation
and validation — everything after `tasks`. It runs in the **central
repository** (router side) and drives the workflows above for you; it is
not `speckit.multirepo.implement`, the worker-side command that runs inside
a member. Arguments: the feature directory under `specs/` (default: the
active feature), `--auto` for a non-interactive run, and `--subagent` for
in-session member dispatch. `--subagent` cannot be combined with
`--report-only`.

1. **Precondition** — the feature must already have `tasks/<member>.md`
   files (from `/speckit.multirepo.tasks`); otherwise it stops and says so.
   It never generates spec, plan, or tasks.
2. **Pre-flight** — `specify workflow run multirepo-check --json`; any
   participant in `no-dispatch` / `no-integration` / `unknown-integration` /
   `command-missing` / `constitution-missing` is reported with its fix and
   nothing is dispatched. Subagent mode checks checkout and governance readiness
   but does not require a headless integration or registered command.
3. **Dispatch** — `specify workflow run multirepo -i feature=<dir>` in the
   background, polling its output (a dispatch may last up to
   `dispatch_timeout` per member). The `confirm` and `review` gates are
   asked in the chat (`workflow resume <run-id> -i review=…`); `--auto`
   pre-approves them. With `--subagent`, the workflow prepares governance
   bundles first, the host launches and waits for agents in each dependency
   wave, and the workflow verifies externally dispatched work before the
   next wave. If the host has no suitable subagent mechanism, the command
   warns and falls back to headless dispatch.
4. **Validation** is the workflow's own: `## Verification` exit codes,
   `verify_retries`, and `verification/<member>.feedback.md` — the command
   reports the outcome per member. In subagent mode it also handles any
   re-dispatch using the workflow's feedback.
5. **Report** — the command prints the HTML path from the step's
   `verification_report_html` output. The step's standalone HTML report
   shows the feature, date, run id, implementation result, and verified
   count; a per-member table of statuses, attempts and failed checks; and
   *Requires attention*, with expected vs actual exit and at most two
   lines of context per failing check. The footer lists sources for a
   deeper review. The chat reports the final workflow status separately
   (including the outcome of the review gate).

**Naming convention.** The extension id is `multirepo` (one word), so
every command is `speckit.multirepo.<name>` — skill
`speckit-multirepo-<name>` (Spec Kit requires an extension's command names
to be `speckit.<extension-id>.<command>`). The workflows (`multirepo`, `multirepo-check`,
`multirepo-bootstrap`) and the step type (`multirepo-implement`) keep their
names.

## Help

`/speckit.multirepo.help` — installed with the extension in the central and
every member repository — answers orientation questions in the agent chat,
in your language: where to start with an idea, which command runs next for
the current repository and feature state, how waves, resume, and governance
work. It detects the repository's role before answering, and it is
read-only: it explains and recommends, never dispatches or edits.

### Who runs what, where

For work that spans repositories, run the standard Spec Kit cycle in the
central repository: constitution once per project, then `specify` →
`plan` → `tasks` per feature. Review each before moving on; `clarify`,
`checklist`, and `analyze` are optional quality gates. Multirepo dispatch
takes over implementation after `tasks`; where installed, use `converge`
after implementation until it reports convergence. For an idea that is
not yet a feature, the optional `assess` extension evaluates evidence
first (go / needs-clarification / kill). For defects, the optional `bug`
extension follows assess → fix → test.

| Where | Invocation | What it does |
|---|---|---|
| Central, agent chat | `speckit.specify`, `speckit.plan`, `speckit.tasks` | Produces the feature's spec, plan and tasks. |
| Central, agent chat | `speckit.multirepo.tasks` | Splits tasks into `tasks/<member>.md` and turns root `tasks.md` into the orchestration page. |
| Central, agent chat | `speckit.multirepo.workspace [audit\|bootstrap]` | Scaffolds or audits the manifest; bootstrap clones missing members with a `url`. |
| Central, agent chat | `speckit.multirepo.domain [auto\|guided [<member>]]` | Maps runtime communication from member code and writes `.specify/memory/domain.md`. |
| Central, agent chat | `speckit.multirepo.reverse [auto [<member>...]\|guided [<member>]\|contracts-only]` | Writes evidence-backed baseline specs in `specs/baseline/<member>/` and proposes type constitutions, without editing the manifest. |
| Central, agent chat | `speckit-multirepo-orchestrate [<feature-dir>] [--auto]` | Runs pre-flight, dispatches split tasks, relays review gates and reports results and the HTML path. Never generates spec, plan or tasks. |
| Central, terminal | `specify workflow run multirepo -i feature=<dir>` | Dispatches implementation in waves with interactive gates. |
| Central, terminal | `specify workflow run multirepo-check [--json]` | Reports readiness and waves without dispatching. |
| Central, terminal | `specify workflow run multirepo-bootstrap [-i dry_run=true]` | Clones missing members from their manifest URLs and git-ignores clones inside the central repo. |
| Central, terminal | `specify workflow resume <run-id>` | Retries a failed run; completed members are skipped when their checks still pass. |
| Member, agent chat | `speckit.multirepo.implement` | Implements this member's task slice; normally dispatched headlessly, not typed. |

Use the invocation form registered by your agent integration (for example,
`speckit-multirepo-tasks` in skills mode or `speckit.multirepo.tasks` otherwise).

### Troubleshooting

- **Tasks are split and you want to implement and validate from chat:** run
  `speckit-multirepo-orchestrate` in the central repo (use `--auto` to
  pre-approve gates). The step writes `<feature>/verification/report.html`.
- **A member failed:** fix it in that member repository, then run
  `specify workflow resume <run-id>` in the central repo. Checked-off
  members whose checks still pass are not dispatched again.
- **A member is not cloned:** run `specify workflow run multirepo-bootstrap`
  in the central repo (requires the member's manifest `url`), or rerun
  with `-i missing=skip` to skip local absences, not configuration errors.
- **Workspace health is unclear:** run `specify workflow run multirepo-check --json`
  in the central repo and inspect `members` in the check step's run state.
- **Tasks were not split:** run `speckit.multirepo.tasks` in the central
  repo. The `after_tasks` hook offers it after `speckit.tasks`.
- **Dispatch order is wrong:** fix `depends_on` in
  `.specify/workspace.yml`; dispatch dependencies are never inferred.
- **Runtime communication is unknown:** run `speckit.multirepo.domain`
  (`auto` for a full sweep, `guided <member>` to start from one member).
  See the `topology` output of `multirepo-check`.
- **Existing code has no baseline specs:** run `speckit.multirepo.reverse`
  before the first feature (`contracts-only` for interfaces, `auto` for
  a full draft, or `guided <member>` to turn observed behavior into
  requirements with the team). If `.specify/memory/domain.md` is absent,
  run `speckit.multirepo.domain` first; reverse uses its confirmed edges.

## Workspace check & scaffolding

Two tools keep the workspace healthy as the team grows:

**`specify workflow run multirepo-check`** — a read-only doctor for the
workspace. It runs the orchestrator step in `dry_run` mode: every declared
member is classified (`ready` / `not-cloned` / `not-initialized` /
`no-integration` / `unknown-integration` / `no-dispatch` / `command-missing` /
`constitution-missing`), participation is computed against the active
feature (or the whole workspace when no feature is given), and dispatch
waves are listed — nothing is dispatched. With a feature, command
installation is checked only for participating members with task checkboxes,
including fully completed tasks. Members without task checkboxes or
verification are not included in the dispatch waves, even if listed in
`repos`. Without a feature, installation is checked across the workspace.
The step looks for the command in the member directory and,
for a Git checkout, in its ancestors up to and including the Git root.
If the default implement command is missing, install or re-register the
multirepo extension with `specify extension add` (see [Install](#install)).
Use `--json` for a machine-readable report:

```sh
run_id=$(specify workflow run multirepo-check --json | jq -r .run_id)
jq '.step_results.check.output.members' .specify/workflows/runs/$run_id/state.json
jq -r '.step_results.check.output.topology' .specify/workflows/runs/$run_id/state.json   # Mermaid diagram
```

(`--json` prints the run outcome — `run_id`, `status`, `gate`, `error`; step
outputs live in the run's `state.json`.)

**`missing: skip`** — for teams where each person has cloned only part of
the workspace. By default (`missing: error`) a participant that is not
cloned locally aborts the run before any dispatch. With `skip`, absent
participants are recorded as `status: missing` (with the reason) and the
ready members are dispatched:

```sh
specify workflow run multirepo -i missing=skip
```

Configuration mistakes (no integration, unknown integration, missing
constitution file) still abort in both modes — `skip` covers local absence,
not manifest errors.

**`specify workflow run multirepo-bootstrap`** — clones the members
missing locally from their manifest `url` (see
[Bootstrapping a fresh checkout](#bootstrapping-a-fresh-checkout--url));
`-i dry_run=true` previews. It runs the orchestrator step in `bootstrap`
mode and dispatches nothing.

**`/speckit.multirepo.workspace`** — agent command for the central repo,
with three modes:

- *Scaffold* (no manifest yet): scans sibling directories and
  subdirectories of the repo root (two levels deep, for mono-repos) for Spec
  Kit projects and proposes a `.specify/workspace.yml` (ids from directory
  names — derived from the relative path when names collide, e.g.
  `apps-web` / `services-web` — and relative paths). It never invents `depends_on` — the dependency
  graph is human knowledge; interactively it asks, headlessly it writes the
  graph empty with a warning
- *Audit* (manifest exists): per-member readiness from `multirepo-check`
  (manual checks if the workflow is not installed or the active feature
  directory is missing), drift detection
  (undeclared Spec Kit projects), and confirmed additions only — existing
  entries and their dependencies are never modified, except that a missing
  `url` is filled from the member's `origin` remote after confirmation
- *Bootstrap* (`bootstrap`, or "configure the workspace" after cloning only
  the central repo): previews and runs `multirepo-bootstrap`, then reports
  members still missing a `url` or not initialized

**`/speckit.multirepo.domain`** — agent command for the central repo that
fills the manifest's domain view (`domain`, `communicates_with`) from
evidence instead of memory. It scans member repositories for the signals of
communication — IaC and deployment descriptors, OpenAPI/AsyncAPI/proto
specs, `.env` and config, HTTP clients, queue/topic/bucket/state-machine
names, the feature `contracts/` — and turns matching resource names into
edges with a channel, a direction, a confidence level, and `file:line`
evidence. Two modes:

- `auto` — sweep every cloned member, present the whole proposal (tables
  plus the Mermaid topology), confirm, write
- `guided [<member>]` — start from the piece you know best and walk the
  flow outward: the agent scans one member, shows what it talks to, you
  correct it and add the business context the code cannot show (what the
  edge carries, who owns it), and the confirmed neighbours become the next
  stops. Stop whenever you want; the rest stays *not mapped*

In both modes the manifest changes only after confirmation (headless runs
write the proposal and touch nothing), only `domain` and
`communicates_with` are written — never `depends_on` — and the result
lands in `.specify/memory/domain.md`: the topology diagram, a
communication table (from, to, channel, direction, confidence, evidence),
external systems, and the team's notes per domain. `/speckit.multirepo.tasks`
reads that map when assigning integration tasks to members.

## Baseline specs for existing code — `/speckit.multirepo.reverse`

A workspace adopted over existing repositories has code but no specs.
`/speckit.multirepo.reverse` (agent command, central repo) reverse-engineers
a **baseline** per member — what it does today — with the same scan engine
and evidence model as `/speckit.multirepo.domain`: every statement cites
`file:line` with a confidence level and is marked `confirmed` (reviewed by
the team) or `unconfirmed` (inferred). Beyond communication, the scan reads
exposed contracts (OpenAPI/proto/GraphQL/AsyncAPI files, route handlers),
the data model (migrations, ORM models, `*.sql`, IaC table definitions),
behaviors (queue/topic consumers, scheduled jobs, state machines), and
implicit conventions (error handling, auth middleware, logging, naming).
Confirmed edges and domain notes from `.specify/memory/domain.md` become
spec context. Three modes:

- `contracts-only` — deterministic: copy the interface spec files found in
  each member, plus the files they reference, to
  `specs/baseline/<member>/contracts/` at the same relative path as in the
  member (so `$ref`/`import` still resolve; content unchanged apart from
  UTF-8/LF), with an `INDEX.md` of kinds, commits, unresolved references,
  and route handlers that have no spec
- `auto [<member>...]` — also draft `specs/baseline/<member>/spec.md`:
  Overview, Interfaces, Data model, Behaviors, External dependencies, open
  questions; confirm, write
- `guided [<member>]` — start from one member: your answer to "what does it
  do for the business?" becomes the Overview verbatim; findings are grouped
  by discovered capability, you state the business rule of each and classify
  every behavior as `intentional` (a `FR-NNN … MUST` requirement) or
  `incidental` (*Observed behavior — not contractual*); confirmed neighbours
  become the next stops, external systems stay external dependencies, and
  you can switch to an automatic sweep at any time

From consistent patterns it also proposes **type constitutions**
(`constitutions/<type>.md`, rules with prevalence and counterexamples): an
existing file is never overwritten — you get a diff and a
`<type>.proposed.md` — and headless runs only ever write `.proposed.md`.
The command writes only under `specs/` and `constitutions/`; it never
modifies `workspace.yml` (it prints suggested manifest lines instead), and
headless runs mark everything `unconfirmed`. Baseline directories are not
features — no plan, no tasks, never dispatched. Spec Kit does not load them
on its own: cite `specs/baseline/<member>/spec.md` in the `/speckit.specify`
or `/speckit.plan` prompt to use it as the current behavior.
`/speckit.multirepo.tasks` reads the baselines of the members a feature
touches: ownership follows what a member exposes (never what it only
consumes), and a task on an interface or entity that already exists keeps its
text but gets an "already exists — extend, do not recreate" note. `/speckit.multirepo.help` recommends the command
when members exist but no baseline specs do.

## What lands in each repository

The design principle: **all feature state lives in the central repository;
member repositories are only destinations for implementation**.

**In members — install time (once, committed):**

- The standard `.specify/` from `specify init` (templates, scripts, local
  `memory/constitution.md`, `integration.json`)
- The extension: `.specify/extensions/multirepo/` + the hook registry in
  `.specify/extensions.yml`
- The agent commands (for example `.claude/skills/speckit-multirepo-implement`)
- A "Multi-repo workspace governance" section in `AGENTS.md` (idempotent,
  marker-delimited; written by `install.sh member`)

**In members — during a feature (runtime):**

- The implemented code and tests — the only new content, so a member's PR is
  a pure implementation diff, with no spec or metadata mixed in

Nothing else, by default:

| Artifact | Lives in | Why |
|---|---|---|
| `spec.md`, `plan.md`, `tasks.md`, per-member task files | Central | Single source of truth |
| Task checkboxes `[x]` | Central (the agent edits the task file through `FEATURE_DIR`) | Progress is feature state, not member state |
| Member's `.specify/feature.json` | Not written | The step runs with `persist_feature: false`, which sets `SPECIFY_FEATURE_NO_PERSIST=1` |
| Workflow runs (`.specify/workflows/runs/`) | Central only | The orchestrator is the single status writer |
| Spec/contract copies | None | The agent reads them live from the central repository |
| Baseline specs (`specs/baseline/<member>/`) | Central | Written by `/speckit.multirepo.reverse` from the member's code; members are only read |
| Verification logs, retry feedback, report (`verification/`) | Central | Written by the orchestrator under the feature directory |

**The one exception, opt-in:** `persist_feature: true` makes the member
record the central feature directory in its `.specify/feature.json` — useful
to keep working on that feature interactively inside the member afterwards.
It is off by default to keep members clean and allow concurrent dispatches
without state races.

**In the central repository:** the feature (`spec.md`, `plan.md`,
orchestration `tasks.md`, per-member task files, `contracts/`, and the
derived `governance/` bundles and `verification/` logs), the workspace manifest, shared
constitutions, and the workflow run history.

## Design notes — the path to a native feature (Route C)

The manifest is deliberately shaped as a candidate native contract:

- `workspace.yml` members (`path`, `integration`, `tasks_file`,
  `depends_on`) map one-to-one onto a hypothetical core step field
  (`project:`/`depends_on`) and workspace resolution in the engine
- The step implements "dumb executor, graph in data": participation comes
  from the feature's `tasks/` directory, order from the manifest — nothing is
  hardcoded in scripts
- If accepted upstream, the extension step becomes a built-in step type and
  the extension commands can merge into the core templates without a format
  break for existing workspaces

Until then, this package is the reference implementation to collect usage
evidence (integration rework, spec→PR lead time, breaking-change rate) for
an upstream RFC.

## Security

See [Security notes](SECURITY.md) for Veracode triage of log-forging findings
in scripts installed by Spec Kit core.

## Limitations (v1)

- Constitution enforcement still happens through the implementing agent:
  the orchestrator now delivers the rules mechanically (bundles assembled
  at dispatch, persistent `AGENTS.md` pointer in members) instead of trusting
  the agent to resolve layer paths. Objective checks (`## Verification`,
  contract-check members) are validated mechanically by exit code, but a
  constitution rule with no corresponding command is still applied by the
  agent alone — encode the mandatory ones as Verification commands;
  member-local constitutions live in the
  member repo by design (their content is embedded in the dispatch-time
  bundle; only workspace and type layers are centralized sources of truth)
- Input validation (CWE-78): every value from the manifest, the step
  configuration or a task file passes through
  `step/multirepo_implement/validation.py` before reaching a subprocess —
  clone `url`/`path` (see the bootstrap), `git check-ignore` paths, the
  step's `command` (a bare command name: no paths, spaces or shell
  metacharacters) and `model`, and the verification argv (exactly
  `<sh> -c <command>`). The Verification command string itself is shell code
  by design and is not sanitized
- Installing the extension copies only its runtime files into
  `.specify/extensions/multirepo/` — `.extensionignore` keeps tests, docs,
  the step/workflow sources (installed separately via `specify workflow
  (step) add`) and release tooling out of consumer repositories
- Verification is only as strong as the commands in the task file: the
  orchestrator checks exit codes and cannot tell a meaningful suite from a
  trivial one, so review the generated `## Verification` sections. Commands
  run in the member repository with the orchestrator's privileges — treat
  task files like any other code you execute
- The watchdog, live log and progress events rely on the integration launching
  its agent through `subprocess.run` (true for the Spec Kit base
  integration); a custom integration that spawns processes differently is
  bounded only in parallel mode, and logged when it ends. The agent's output
  is piped, so it does not see a terminal on stdout/stderr. It stays in the
  orchestrator's process group, so Ctrl+C, Ctrl+Z and hang-ups behave as
  usual.
  On timeout the agent is frozen and its process tree is killed —
  descendants first (found through parent/child links, so also those that
  moved to another process group or session), then the agent. Descendants
  already re-parented to init (double-forked daemons, background services
  detached with `&` from a shell that has since exited) are out of reach
  and can survive the timeout
- No automatic cross-repo contract synchronization (contract-check members
  verify, they do not sync): follow the
  [contract-driven development guide](https://github.com/github/spec-kit/blob/main/docs/guides/contract-driven-development.md)
  and keep contracts under the feature's `contracts/` directory
- No bundle/catalog packaging yet: install via `install.sh` (local paths) or
  adapt the three `--dev` commands to URLs
- Parallel waves capture agent output instead of streaming it (interleaved
  live streams would be unreadable); sequential waves stream live

## Development

Requires [uv](https://docs.astral.sh/uv/). `scripts/dev/check.sh` is the single
entry point, shared with CI; it syncs `.venv` from `uv.lock` (pinned
`specify-cli`, pytest, ruff, mypy, shellcheck) on first use:

```sh
scripts/dev/check.sh                    # lint, types, then the whole test suite
scripts/dev/check.sh lint               # ruff + bash -n + shellcheck
scripts/dev/check.sh types              # mypy
scripts/dev/check.sh test tests/test_workspace.py -k waves   # any pytest arguments
```

To see the orchestrator work end to end, `scripts/dev/check.sh sandbox list`
prints the scenarios (the feature map: waves, retries, timeouts, holds,
contract checks, …) and `scripts/dev/check.sh sandbox run <scenario>` builds a
throwaway workspace, installs the step and workflows with the real `specify`
CLI, runs the workflow against a fake agent (`tests/fixtures/fake-agent.sh`)
and writes `evidence.json` (per-member results, orchestration page, agent
calls, verification report). `tests/test_sandbox.py` compares every scenario
with `tests/golden/sandbox/<scenario>.json`; after an intended behavior change,
regenerate with `UPDATE_GOLDEN=1 scripts/dev/check.sh test tests/test_sandbox.py`
and review the diff.

`tests/test_workspace.py` covers the manifest parser/validator and wave
computation; `tests/test_step.py` covers step execution with a stubbed
integration; `tests/test_e2e_workflow.py` installs the components through the
real CLI and runs/resumes a workflow against a fake agent executable
(`SPECKIT_INTEGRATION_CLAUDE_EXECUTABLE`).

## Releasing

Two branches: `develop` receives every PR and is the beta channel; `main` is
the stable channel and only moves when a release is published.

- **Betas**: every push to `develop` that passes CI publishes
  `<next minor>-beta.<N>` (`.github/workflows/prerelease.yml`). The tag points
  at a detached commit with the beta version in `extension.yml`, so `develop`
  is not touched; only the five most recent betas are kept.
- **Releases**: run **Actions → Release → Run workflow** on `develop` with the
  new version (`X.Y.Z`). The workflow runs the full check, stamps the version
  into `extension.yml`, the README install examples and `CHANGELOG.md` (the
  `[Unreleased]` section becomes the release notes), commits and tags
  `vX.Y.Z`, pushes `develop` and fast-forwards `main` to it, builds the step
  archive with `./make-release.sh` and publishes the GitHub release.

See [CONTRIBUTING.md](CONTRIBUTING.md). The extension installs straight from
the tag archive; the custom step ships as a dedicated release asset because
`specify workflow step add --from` expects `step.yml` at the archive root.
