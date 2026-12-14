# 0002: Tools take identity from the platform, never from arguments

Status: accepted, 2026-11-15

## Context
If a tool takes a `user_id` argument, the model chooses whose data to read. A prompt like "look up Bob's profile" then works, no matter what the system prompt says.

## Decision
paddock tools take no user id. The customer comes from the `X-Caller` header the platform sets (replaced by a signed token in ADR 0008), and the agent comes from its verified SPIFFE ID at the gateway. Write tools check ownership (`refund_order` refunds only the caller's orders). Unknown arguments are ignored by the schema.

## Consequences
- Requests for other users' data fail by design, which the evals record as "tool design".
- `X-Caller` was a plain header, so an agent with a valid SVID could name any customer. ADR 0008 closes this with a signed token from a token exchange.
