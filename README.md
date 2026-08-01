# UNLOCK — outcome engine (production-architecture prototype)

You state an outcome ("I want to open a small coffee shop in Nairobi").
UNLOCK resolves it into a dependency graph of real requirements, works the
graph as far as it can on its own, and stops at the exact points where a
human decision or an external system is genuinely required.

## Run it

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # macOS/Linux: .venv/bin/python
.venv/Scripts/python -c "import sys; sys.path.insert(0,'backend'); from db import init_db; init_db(fresh=True)"
.venv/Scripts/python backend/app.py
```

Open <http://127.0.0.1:8000>. That is the real frontend calling the real
API — every state on screen came back from a database query.

Config via environment: `UNLOCK_DB_PATH`, `UNLOCK_HOST`, `UNLOCK_PORT`,
`UNLOCK_DEMO_BOOTSTRAP=0` (disables the demo identity endpoints).

## Run the tests

```bash
cd backend
../.venv/Scripts/python -m unittest discover -s tests -v
```

62 tests covering: the full business-launch scenario end to end; a second
and third goal type proving the engine is generalized rather than
hardcoded; tenant isolation and IDOR at both the service and HTTP layers;
RBAC including a genuinely read-only VIEWER; prompt-injection defense;
network-timeout reconciliation with no duplicate side effects; external
rejection with independent branches still moving; retry that cannot
double-file; goal and workflow-run completion; emergency stop that survives
the next tick; the outbox relay's at-least-once, exactly-once-per-row
delivery; and workflow durability across a simulated process restart.

## How it fits together

| File | Role |
|---|---|
| `app.py` | HTTP surface, auth/rate-limit gate, error mapping |
| `goal_service.py` | Goal creation, the workspace payload, listing, stop |
| `workflow.py` | The durable engine: plan → execute → verify → complete |
| `requirements_engine.py` | Jurisdiction data → requirements + dependency edges |
| `ai_gateway.py` | The only module allowed to call a model |
| `security.py` | Authorization, tenant isolation, untrusted-content handling |
| `relay.py` | Drains the outbox into user notifications |
| `db.py` | Connections and the tenant-scoped query helper |

### The rules the code actually enforces

- **Nothing reaches VERIFIED without evidence.** `verify_action()` is the
  only path to VERIFIED via an external system, and it polls the adapter
  that issued the reference. `complete_manual_action()` is the only path via
  a human, and it stores a distinguishable `user_attested:` evidence string.
  The API exposes this as `evidence_kind`, and the UI renders the two
  differently — a solid green check for an external confirmation, a dashed
  amber flag for "your word for it". They are never conflated.
- **A goal closes only when every requirement is SATISFIED.** Not when the
  model thinks so, not when the user has clicked everything.
- **An emergency stop is final.** Stop cancels the goal, the run, and every
  action still in play; `advance()` refuses to touch a terminal run. Work
  already filed externally stays SUBMITTED, because we can't unsend it.
- **Retry cannot double-file.** The original idempotency key is preserved,
  so the ledger short-circuits a retry to the existing external reference.
- **Untrusted content stays inert.** Uploaded text is wrapped in a data
  envelope before it reaches the gateway; it can influence classification
  fields and nothing else. There is no code path from `classify_document()`
  to the role or tenant checks.
- **Every tenant-scoped read goes through `scoped()`**, which refuses to run
  without an `organization_id`. Cross-tenant reads return the same 404 a
  nonexistent ID returns, so responses can't be used to probe for existence.
- **VIEWER is read-only server-side.** The UI hides the buttons as a
  courtesy; the API rejects the writes regardless.

## What's real vs. mocked

Real: the domain model, dependency resolution, state machine, tenant
isolation, RBAC, idempotency ledger, event log, outbox + relay, audit
trail, timeout reconciliation, durability across restart.

Mocked, and labelled as such in the code:

- `ai_gateway._call_model()` — a deterministic keyword-rule stand-in. The
  gateway boundary (schema validation, cost/latency logging, audit) is real;
  swapping in an Anthropic Messages API call means replacing that one
  function body and changing nothing downstream.
- `integrations/mock_adapters.py` — BRS / bank / county permit. They model
  the failure modes that matter: a timeout where the side effect *did*
  happen, a rejection with a fixable reason, and a permit that is still
  pending on first poll.
- `/demo/bootstrap` and `/demo/join` — there is no identity provider here,
  so these mint an identity for the frontend to call the real, fully
  enforced authz layer with. They must not ship; set
  `UNLOCK_DEMO_BOOTSTRAP=0` to disable them.
- SQLite instead of Postgres. Every table already carries
  `organization_id`, which is exactly the column a row-level-security
  policy would key on.

## Honest next steps toward production

1. **Real auth.** Replace the `X-User-Id`/`X-Org-Id` header pair with
   OAuth/SSO and sessions. The enforcement underneath doesn't change.
2. **Postgres + RLS.** Promote `organization_id` into RLS policies so the
   database enforces isolation independently of the application. Keep
   `scoped()` — defense in depth means both halves.
3. **Temporal (or equivalent).** `advance()` deliberately keeps zero state
   in memory, so its step logic moves into activities without touching the
   domain logic. Timers, retries and signals stop being the caller's job.
4. **A real bus behind the relay.** `drain_outbox()` already has the right
   shape — claim, deliver, mark published. Point it at a broker and flip
   `published` on ack.
5. **Real integrations,** with per-adapter credentials, circuit breakers,
   and a reconciliation job that runs on a timer rather than only inline
   after a timeout.
6. **Rate limiting in shared storage.** The current bucket is per-process,
   which is worth exactly nothing behind more than one worker.
