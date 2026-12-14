# 0008: Signed customer identity through token exchange

Status: accepted, 2026-12-14

## Context
ADR 0002 took the customer out of the model's hands, but the customer still travelled as a plain `X-Caller` header. Any agent with a valid SVID could name any customer. Eval case `gw-gap-001` showed it: support-agent's real identity plus `X-Caller: bob` returned Bob's profile. The gateway proved which agent was calling. Nothing proved which customer it was calling for.

Options checked:
- Pass the customer's login token through to the tools. One stolen token would then work from any agent, and the tools would accept tokens meant for something else.
- Let the gateway check the login token too. Same problem: the token does not say which agent may use it.
- Run a full identity provider such as Keycloak for the exchange. It would work, but it is a large service for one endpoint on a laptop cluster.

## Decision
A small token exchange service, `sts/server.py`, implements the on-behalf-of case of OAuth 2.0 Token Exchange (RFC 8693).

1. The customer app sends the agent a login token in `X-Customer-Token`. It is signed by the shop's login and its audience is `paddock-sts`.
2. The agent's sidecar sends that token to the exchange together with the pod's own JWT-SVID for the same audience.
3. The exchange checks both signatures, issuers, audiences and expiry. It returns a token for `paddock-tools` that lasts at most 5 minutes, and never longer than the login token. `sub` is the customer and `act.sub` is the agent's SPIFFE ID.
4. The gateway checks the agent's SVID as before and writes the verified SPIFFE ID into `x-agent-spiffe-id`, overwriting any value the caller sent.
5. The tool server checks the exchanged token and that `act.sub` matches `x-agent-spiffe-id`.

The tool server mounts only public keys, so it can check tokens but not make them. `X-Caller` is gone.

The demo has no real login. `evals/customer_tokens.py` stands in for it, with a key in a Secret that only a cluster admin can read.

## Consequences
- An agent cannot act for a customer without that customer's signed token. `gw-gap-001` is now blocked.
- An exchanged token copied to another agent is refused. `scripts/customer-identity-test.sh` proves this and 11 other cases as a compromised agent that skips the sidecar.
- A compromised agent can still act for customers whose login tokens it has received, until those expire. The gateway allowlist still limits which tools it can use. There is no revocation.
- Every customer call now depends on the exchange. The sidecar reuses an exchanged token until 30 seconds before expiry. If the exchange is down, customer calls fail closed with 503.
- A long session needs a login token that outlives a crash. The resume demo uses a one hour token.
- The public keys are mounted from a ConfigMap. Rotating a key means rerunning `scripts/identity-keys.sh` after deleting the Secret, then restarting the exchange and the tool server.
