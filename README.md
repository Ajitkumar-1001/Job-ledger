<div align="center">

# Job Ledger

**The model only drafts and labels. Rules decide. People approve spending.**<br>
A facilities work-order system, designed so that every decision can be replayed and verified.

[![Python ≥ 3.14](https://img.shields.io/badge/python-%E2%89%A5%203.14-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)

[Why](#why) · [How it will work](#how-it-will-work) · [Status](#status) · [Quickstart](#quickstart) · [Design decisions](#design-decisions) · [Threat model](#threat-model)

</div>

Job Ledger follows one facilities work order through two checkpoints that people control: approving the work before it starts, and reviewing the invoice after it ends. Its target is zero false passes on the 12 golden close-out cases.

> [!NOTE]
> **Early build.** Only the database core exists so far: tables for workspaces, proposals, commits and the ledger, plus the FR-001 binding between a proposal's status and its ledger event. The API, the screens and the model calls are specified but not built. See [Status](#status).

## Why

AI suggestions in operations software are easy to demonstrate and hard to trust. Approval limits, compliance blocks and audit trails often live only in the screen, and a model's output is often taken as a decision. Job Ledger takes the opposite approach: the model only drafts and labels, deterministic rules decide, people approve spending, and every step lands in an append-only record whose integrity anyone can check.

## How it will work

|  | Act 1 · before the work | Act 2 · after the work |
|---|---|---|
| **The model will** | draft the work order from a free-text request | label each invoice line and the technician's report |
| **The rules will** | check the approver's authority and the vendor's insurance and license, inside the database | mark each check PASS, FLAG, Can't tell or NOT_APPLICABLE, with linked evidence |
| **People will** | approve, edit or reject each proposal, up to their own limit | record one disposition per review |

Both acts will append to one decision record. Replay will re-run any rule decision from its stored inputs without calling the model, and verify will recompute a work order's hash chain and name the first broken link.

Out of scope by design: real sign-in, payments, notifications, integrations with other systems, OCR and photo analysis.

## Guarantees

A disabled button is only a hint. Every guarantee below is a PostgreSQL rule, not an API check, so once built it holds whatever client sends the request.

| Guarantee | Enforced by | Requirement | Status |
|---|---|---|---|
| A status change and its ledger event commit together, or not at all | Two deferred constraint triggers | FR-001 | ✅ Built for proposals and commits |
| The ledger is append-only | Grants and an immutability trigger | FR-002 | Planned · M1 |
| Each workspace sees only its own rows | Row-level security | FR-064 | Planned · M1 |
| Nobody approves above their authority limit | `jl_transition_proposal` | FR-016 | Planned · M2 |
| An approval takes effect exactly once | A unique key on `commits.proposal_id` | FR-018 | Planned · M2 |

### How the binding works

An approval changes the proposal's status and inserts a commit row. Both point at a ledger event that the caller writes in the same transaction. Two deferred constraint triggers wait until `COMMIT`, then check that the event exists and names that proposal, its new status and the commit. If it doesn't, PostgreSQL refuses the whole transaction.

```mermaid
sequenceDiagram
    autonumber
    participant App as jl_app session
    participant DB as PostgreSQL
    App->>DB: BEGIN
    App->>DB: approve through jl_transition_proposal, naming ledger event E
    Note over DB: the proposal becomes COMMITTED<br/>and a commit row points at E
    App->>DB: INSERT ledger event E
    App->>DB: COMMIT
    Note over DB: the deferred bindings run now
    alt E exists and names this proposal, status and commit
        DB-->>App: committed, state and ledger agree
    else E is missing or names something else
        DB-->>App: BINDING_EVENT_MISSING, nothing is saved
    end
```

[`tests/db/test_bindings.py`](tests/db/test_bindings.py) covers both outcomes. An approval without its event is refused (acceptance check AC-001a), and so is one whose event names the wrong status or proposal, or leaves out the commit. An approval with a matching event commits. AC-001b checks the same guarantee through the approve endpoint and arrives with the M2 API. Work orders, reviews and dispositions get the same binding when their tables are built.

## Status

Snapshot as of 14 December 2026.

| | Milestone | Highlights | Status |
|---|---|---|---|
| **M1** | Ledger and seed | Bindings, append-only ledger, event numbering, hash chain, insert-only documents, workspaces, seed command | **In progress.** FR-001's M1 part built (AC-001a); 10 requirements to go |
| **M2** | Act 1 API | Proposals, approvals and commits, with authority and compliance checks in the database; AC-001b | Planned |
| **M3** | Act 1 screens | Decision cards, timeline, free-text intake | Planned |
| **M4** | Act 2 engine | The close-out review and its rule checks | Planned |
| **M5** | Act 2 screens | The review page and dispositions | Planned |
| **M6** | Evals, replay, deploy | Recorded evals that fail CI on any false pass, replay, workspace retention, deployment | Planned |
| **M7** | Extras | Optional, lower-priority features | Planned |

## Quickstart

You need [uv](https://docs.astral.sh/uv/) and a PostgreSQL 18 server with:

- two login roles: `jl_owner`, which owns every object and runs the migrations, and `jl_app`, the API's request role;
- a database whose name ends in `_test`, owned by `jl_owner`.

The defaults in [`tests/conftest.py`](tests/conftest.py) expect `localhost:55432/jobledger_test`, served by a local Docker container. They include local development passwords, meant only for that disposable test database. To use another server, set both URLs:

```bash
export MIGRATE_DATABASE_URL='postgresql://jl_owner:<password>@<host>:<port>/<name>_test'
export DATABASE_URL='postgresql://jl_app:<password>@<host>:<port>/<name>_test'
```

Then run the tests. On the first run, uv builds the environment from `uv.lock`.

```bash
uv run pytest
```

> [!WARNING]
> Every test session runs `DROP SCHEMA public CASCADE` on that database and rebuilds it from the migrations. It refuses to start unless the name ends in `_test` and both URLs name the same database.

To apply the migrations to another database, run them as `jl_owner`. The command prints the versions it applied, or `applied: []` when there is nothing to do.

```bash
MIGRATE_DATABASE_URL='postgresql://jl_owner:<password>@<host>:<port>/<database>' uv run python -m jobledger.db.migrate
```

## Project layout

```text
jobledger/db/
├── migrate.py                     applies numbered SQL migrations, one transaction each
└── migrations/
    └── 001_fr001_bindings.sql     workspaces, ledger, proposals, commits and the FR-001 bindings
tests/
├── conftest.py                    rebuilds the _test database from the migrations
└── db/test_bindings.py            FR-001: a status change and its event commit together
plans/
├── 2026-12-08-fr-001-ledger-binding.md    the FR-001 plan; its approve-route tasks are cancelled
└── 2026-12-14-fr-001-decision.md          the FR-001 scope decision: AC-001b moves to M2
pyproject.toml, uv.lock            Python ≥ 3.14, psycopg 3, pytest
```

## Design decisions

- **The database is the last guard.** Rules that protect money or the record belong in PostgreSQL (grants, constraints, triggers, `SECURITY DEFINER` functions and, later, row-level security), not in API code alone.
- **Bindings are deferred constraint triggers.** They judge the transaction at `COMMIT`, so the order of writes inside it doesn't matter. The proposal binding re-reads its row as the transaction leaves it, so a status that never rests, such as `APPROVED` on the way to `COMMITTED`, needs no event of its own.
- **Bindings fire first.** Their names start with `A_`, so they run before PostgreSQL's own foreign-key triggers and report `BINDING_EVENT_MISSING` rather than a foreign-key error.
- **Ledger event ids come from the caller.** A status row can then name its event before the event is written, and both land in one transaction.
- **Plain SQL.** psycopg 3 and hand-written SQL, with no ORM, queue, cache or agent framework, because no requirement needs one.
- **Numbered migrations, never edited.** `python -m jobledger.db.migrate` applies each `NNN_*.sql` file not yet recorded in `schema_migrations`, one transaction per file. A change to an applied file goes in a new file.
- **Tests start from nothing.** Each session drops the test schema, applies every migration, then applies them again to prove the second run changes nothing.
- **Only what a requirement needs.** A migration adds only the tables and columns its acceptance checks use. `ponytail:` comments mark deliberate shortcuts and say when to upgrade them.

## Threat model

What must stay true: approvals, commits and the ledger can't be forged or rewritten, workspaces stay apart, and credentials and the model budget stay safe. The design treats browser input as untrusted, and the model's output as untrusted until a schema and a checker accept it. PostgreSQL makes the final call.

**Enforced today**

- `jl_app`, the API's request role, holds only `SELECT` and `INSERT` on the ledger and only `SELECT` on proposals and commits. It changes a proposal only through `jl_transition_proposal`, a `SECURITY DEFINER` function with a fixed `search_path`.
- For proposals and commits, a change can't be saved without its matching ledger event. A committed proposal can't be approved again, and a proposal can't be approved under another workspace's id.

**Not enforced yet**

- `jl_transition_proposal` checks no authority, amount, expiry or compliance, so any `jl_app` session can approve a pending proposal. Those checks arrive with FR-016 in M2.
- There is no row-level security (FR-064), no immutability trigger (FR-002) and no hash chain (FR-005) yet. With no API, there is no identity handling either.

**Limits by design**

- Identity is a claim. Any visitor will be able to act as any seeded actor, and the server will enforce authority for whichever actor is chosen. A production version would take the actor from a verified sign-in.
- The hash chain will make any edit or removal of a stored event visible to anyone who recomputes it. It won't stop a database superuser from rewriting a whole chain consistently, prove that the inputs were true, or timestamp events against an outside clock.

## What is synthetic

Everything. There is no seed data yet; it arrives with FR-061 in M1. When it does, every name, site, phone number (555-01xx range) and coordinate will be invented. Every metric will describe synthetic cases only: 12 close-out cases and 8 approval cases. No real customer or personal data is used.

## How work happens

Work moves one requirement at a time. IDs such as FR-001 (a functional requirement) and AC-001a (one of its acceptance checks) come from the product requirements document, which is kept out of version control. `plans/` holds the plans and decisions written so far.
