# 0007: Idempotency keys for write tools, stored in the session log database

Status: accepted, 2026-11-27

## Context
A harness can crash after `refund_order` runs but before the result reaches the session log. The new pod sees a `tool_call` with no `tool_result` and calls the tool again. Without protection the customer is refunded twice. The session log's own idempotency key (ADR 0004) stops duplicate events, not duplicate side effects in the tool.

## Decision
`refund_order` takes a required `idempotency_key`. The tool records each refund in a `refunds` table with primary key `(caller, idempotency_key)`, using `INSERT ... ON CONFLICT DO NOTHING`. If the key is new, the refund happens and its result is stored. If the key exists for the same order, the tool returns the stored result and refunds nothing. If the key exists for a different order, the tool returns an error.

The harness builds the key as `<session_id>:<step>`. Both parts come from the log, so a new pod sends the same key for the same step. No extra state is needed.

The table lives in the existing session log Postgres. It is durable, already deployed, and already append-only by trigger. The tool server joins as a session log client with its own login, `paddock_tools`. That login has SELECT and INSERT on `refunds` and nothing else. The harness login has no access to `refunds`. Keys are scoped by caller, so one customer's key cannot collide with another's.

`delete_account` follows the same pattern (added 2026-12-08). It takes a required `idempotency_key` and records each request in an `account_deletions` table with the same primary key, the same append-only trigger and the same grants. A replayed key returns the stored result. The tool policy is unchanged: no identity may call `delete_account` through the gateway. The test calls it from inside the tool server pod, on loopback, so no allow rule was added to test it.

## Consequences
- A crashed harness can retry any step. A refund runs at most once per key (`scripts/idempotency-test.sh`, `scripts/resume-demo.sh`).
- The ledger rejects UPDATE and DELETE, even from the superuser. The test checks this too. The guard names the table in its error.
- The tool server now depends on Postgres for refunds. Read tools do not touch it.
- A bug in the tool server cannot read or write the session log, and a harness cannot forge a refund row.
- Init scripts run only on a new database. `make migrate` (`scripts/sessionlog-migrate.sh`) applies the `refunds` schema and the `paddock_tools` login to an existing one and is safe to rerun.
- The key is a tool argument, not a header the platform sets. A model calling the tool directly must supply its own key.
