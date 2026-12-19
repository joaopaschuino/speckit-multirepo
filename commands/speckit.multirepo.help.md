---
description: Explain the Spec Kit workflow and the multirepo workspace flow, and recommend the next command for this repository's role and feature state
scripts:
  sh: scripts/bash/check-prerequisites.sh --json
  ps: scripts/powershell/check-prerequisites.ps1 -Json
  py: scripts/python/check_prerequisites.py --json
---

## User Input

```text
$ARGUMENTS
```

Optional: the user's question, in any language (for example "tenho uma ideia,
por onde começo?", "how does resume work?", "what do I run next?"). When
empty, produce the orientation report described in Step 4 for the current
repository and feature state.

## Purpose

This is the multirepo extension's help command. It orients the user in the
Spec Kit workflow and in the multirepo workspace flow, answers "how does
this work" questions, and recommends the concrete next command. It is
**read-only**: it explains and recommends — it never dispatches workflows,
never edits feature files, never modifies the workspace manifest. It works
in the central specs repository and in every member repository.

## Step 1 — Identify this repository's role

Determine the role before answering; the answer depends on it:

1. `.specify/workspace.yml` exists → this is the **central specs
   repository** of a declared workspace. Read it: the member ids, `path`s,
   `depends_on` graph, per-member `constitution` files, and `integration`s.
2. Otherwise, if this repository's `AGENTS.md` contains the
   `<!-- SPECKIT-MULTI-REPO:GOVERNANCE -->` marker → this is a **member
   repository**. Its feature and tasks live in a central specs repository
   elsewhere on disk.
3. Otherwise → a **Spec Kit project with the extension installed but no
   workspace role** — typically a central repository whose manifest was not
   scaffolded yet.

Also note whether `SPECIFY_FEATURE_DIRECTORY` is set (a dispatched, headless
context) and read `.specify/extensions.yml` to list which extensions are
actually installed.

## Step 2 — Determine the feature state

Run `{SCRIPT}` from the repo root and parse FEATURE_DIR. The script honors
`SPECIFY_FEATURE_DIRECTORY`; interactively it may also resolve this repo's
`.specify/feature.json`. If it fails (no feature for the current branch),
treat that as "no active feature" — not an error. When FEATURE_DIR exists,
check which of these exist and report the state they imply:

- `spec.md` / `plan.md` / `tasks.md` → how far the standard SDD cycle went
- `tasks/<member>.md` files → whether `/speckit.multirepo.tasks` already
  split the tasks
- `governance/` → bundles from a previous dispatch
- the latest run under `.specify/workflows/runs/` → last dispatch outcome
  (completed / failed / awaiting resume)

In the central repository, also check — independently of any feature —
whether baseline specs exist: `specs/baseline/*/spec.md` (written by
`speckit.multirepo.reverse`). Members declared in the manifest with no
baseline at all mean a brownfield workspace whose existing code is not yet
described by any spec.

## Step 3 — Consult the installed documentation

Read `.specify/extensions/multirepo/README.md` for the command table
("Who runs what, where") and troubleshooting guidance. Match those
instructions to the role, installed extensions and feature state from
Steps 1 and 2. Use the invocation form registered by this repository's
agent integration. If the README is missing, answer from the detected
role and state and give a next command you know is available; do not
invent commands or flags.

**The workspace model.** All feature state lives in the central specs
repository; members produce only implementation code. The central
repository splits tasks, assembles workspace, member-type and local
governance (the most restrictive rule wins), and dispatches participating
members in waves ordered by `depends_on`. Runtime communication
(`domain`, `communicates_with`) does not affect dispatch. Baseline specs
describe existing code and are context, not dispatched work.

**Naming convention.** The extension id is `multirepo`: commands are
`speckit.multirepo.<name>` (skills `speckit-multirepo-<name>`).
The workflow and step ids keep their names.

## Step 4 — Answer shape

- Answer the user's actual question first, in their language; add only the
  orientation that helps next. When `$ARGUMENTS` was empty, produce a short
  orientation report instead: this repository's role, the feature state from
  Step 2, and one recommended next action. In the central repository with
  declared members but no baseline specs and no feature yet, that action is
  `speckit.multirepo.reverse` (`guided <member>` interactively).
- Always end with the concrete next command and where it runs (which
  repository, agent chat vs terminal).
- Recommend only what is installed in this repository; when a
  recommendation depends on a missing extension or a missing manifest, say
  what to install or scaffold first (`specify extension add multirepo`,
  `speckit.multirepo.workspace`).
- For depth beyond this command, read the extension's own `README.md` and
  `docs/tutorial.md` under `.specify/extensions/multirepo/` when present,
  instead of guessing.
