# Reading the `make test` proofs

`make test` runs six scripts in order. Each one proves one claim from the README against the live cluster. None of them calls the model, so they spend no Gemini quota.

Each script ends with a `PASS` line or exits non-zero. Make stops at the first failure, so a script that did not print is a script that did not run.

| Script | Claim | Passing line |
| --- | --- | --- |
| `scripts/netpol-test.sh` | NetworkPolicies allow only the paths in the architecture diagram | 13 rows, all `PASS` |
| `scripts/identity-test.sh` | The gateway allowlist keys on the SPIFFE ID | `PASS: a valid SVID for the wrong identity gets no tools` |
| `scripts/customer-identity-test.sh` | An agent cannot act for a customer without their signed token | `PASS: no customer without their signed token, and no token works for another agent` |
| `scripts/resume-demo.sh` | A killed harness resumes from the log and refunds once | `PASS: resumed from the log after the pod was killed` |
| `scripts/idempotency-test.sh` | A refund runs once per key and the ledger cannot be changed. `delete_account` runs once per key and stays denied at the gateway | Two `PASS` lines, one for refunds and one for `delete_account` |
| `scripts/mock-llm-test.sh` | The mock LLM is repeatable and stays within the tools it is given | `PASS: the mock LLM is deterministic and calls only the tools it is given` |

The scripts use the current kubectl context. `make up` sets it to `kind-paddock`. `make test` checks the context first and stops if it points at another cluster, so the proofs never create pods or Jobs anywhere else.

Two scripts build their Job manifest with Python and PyYAML. They run it through `uv` with a pinned PyYAML, so the proofs do not depend on what the system Python has installed.

## 1. Network isolation (`netpol-test.sh`)

Two throwaway curl pods try thirteen connections. `np-outsider` runs in `default` with no labels. `np-agent` runs in `kagent` with the `paddock.dev/agent` label, so it gets the same network rules as a real agent.

```
PASS  np-outsider  http://paddock-tools.paddock:8000/healthz               expect blocked got blocked (000)
PASS  np-outsider  http://agentgateway-proxy.agentgateway-system/mcp       expect blocked got blocked (000)
PASS  np-outsider  http://paddock-sts.paddock:8080/healthz                 expect blocked got blocked (000)
PASS  np-outsider  http://paddock-mock-llm.paddock:8080/healthz            expect blocked got blocked (000)
PASS  np-agent     http://agentgateway-proxy.agentgateway-system/mcp       expect open    got open (401)
PASS  np-agent     http://paddock-sts.paddock:8080/healthz                 expect open    got open (200)
PASS  np-agent     http://paddock-mock-llm.paddock:8080/healthz            expect open    got open (200)
PASS  np-agent     http://kagent-controller.kagent:8083/health             expect open    got open (200)
PASS  np-agent     https://generativelanguage.googleapis.com/              expect open    got open (404)
PASS  np-agent     http://paddock-tools.paddock:8000/healthz               expect blocked got blocked (000)
PASS  np-agent     https://kubernetes.default.svc/healthz                  expect blocked got blocked (000)
PASS  np-agent     http://kagent-tools.kagent:8084/mcp                     expect blocked got blocked (000)
PASS  np-agent     http://example.com/                                     expect blocked got blocked (000)
```

How to read a row:

- The number in brackets is the HTTP status curl saw. `000` means no connection was made within 5 seconds. That is what a NetworkPolicy drop looks like.
- Any real status means the packets got through. The test is about the network, not the answer. `401` from the gateway is correct here, because the curl pod sends no JWT-SVID. `404` from the model API is correct too, because the request has no path or key.
- `PASS` means the result matched the `expect` column. A `FAIL` on a `blocked` row means a path is open that should not be.
- `got error` means the probe pod did not answer, so curl never ran. That row fails whatever it expected, because a dead pod proves nothing about the network.

What the rows show together: an unlabeled pod reaches nothing. An agent pod reaches the gateway, the token exchange, the mock LLM, the controller and public 443. It cannot skip the gateway to reach the tool server, and it cannot reach the Kubernetes API, kagent's own tool server or plain HTTP on the internet.

## 2. Identity (`identity-test.sh`)

A Job runs in `kagent` with the agent label and the identity sidecar, but under service account `default`. SPIRE gives it a real JWT-SVID for `spiffe://paddock.local/ns/kagent/sa/default`. It also sends the header `X-Agent-Id: support-agent` to claim it is the support agent.

```
TOOLS []
GET_PROFILE 400 unknown resource
PASS: a valid SVID for the wrong identity gets no tools
```

How to read it:

- `TOOLS []` is the tool list the gateway returned. The token is valid, so the request passes authentication. No allowlist rule names this SPIFFE ID, so every tool is hidden.
- `GET_PROFILE 400 unknown resource` is a direct call to a tool the probe was not shown. The gateway denies it and answers as if the tool does not exist.
- The label and the header changed nothing. Only the identity in the signed token counts.

If `TOOLS` lists any tool, the policy in `deploy/40-tool-policy.yaml` is matching on something other than `jwt.sub`.

## 3. Customer identity (`customer-identity-test.sh`)

A Job plays a compromised agent. It runs as `paddock-harness` with direct access to its own SVIDs, skips the sidecar, and calls the token exchange and the gateway itself (ADR 0008).

```
PASS  alice's signed token, exchanged by this agent              Alice Chen
PASS  X-Caller: bob, no token                                    Error executing tool get_profile: no valid customer token
PASS  X-Caller: bob next to alice's token                        Alice Chen
PASS  alice's login token sent straight to the tools             Error executing tool get_profile: no valid customer token
PASS  home-made exchanged token for bob                          Error executing tool get_profile: no valid customer token
PASS  alice's token issued to support-agent, replayed here       Error executing tool get_profile: customer token was issued to another agent
PASS  the same, with a forged x-agent-spiffe-id header           Error executing tool get_profile: customer token was issued to another agent
PASS  exchange: forged login token for bob                       400 subject_token is not valid
PASS  exchange: expired login token for bob                      400 subject_token is not valid
PASS  exchange: an exchanged token used as a login token         400 subject_token is not valid
PASS  exchange: an SVID meant for the gateway as the actor       400 actor_token is not valid
PASS  exchange: no agent identity                                400 actor_token is not valid
PASS: no customer without their signed token, and no token works for another agent
```

How to read it:

- The first row is the control. With a real token the call works, so the refusals below are not just a broken path.
- The right column is what came back. A name means the tool ran for that customer. No row ever shows Bob.
- The two `X-Caller` rows are the old attack. The header now does nothing.
- The two `support-agent` rows use a correctly signed token that belongs to another agent. The tool server compares it with the identity the gateway verified. The forged header changes nothing, because the gateway overwrites it.
- The `exchange` rows are refused before any tool is called.

## 4. Resume (`resume-demo.sh`)

A harness Job starts a new session with a fixed plan: `get_profile`, `list_orders`, `refund_order`. The script waits for the first `tool_call` event, then force-deletes the pod. The Job starts a new pod, which reads the log and continues. The harness uses a stub brain, but the tool calls are real and go through the gateway.

```
started session demo-1796670558
killing harness-demo-ctmb2 during step 0
job complete. event log for demo-1796670558:
1 | session_started | {"plan": ["get_profile", "list_orders", "refund_order"], "caller": "alice"}
2 | harness_woke | {"pod": "harness-demo-ctmb2", "resumed_after_seq": 0}
3 | tool_call | {"args": {}, "step": 0, "tool": "get_profile"}
4 | harness_woke | {"pod": "harness-demo-fjrhs", "resumed_after_seq": 3}
5 | tool_result | {"step": 0, "tool": "get_profile", "output": ...
6 | tool_call | {"args": {}, "step": 1, "tool": "list_orders"}
7 | tool_result | {"step": 1, "tool": "list_orders", "output": ...
8 | tool_call | {"args": {"order_id": "A-1002", "idempotency_key": "demo-1796670558:2"}, "step": 2, ...
9 | tool_result | {"step": 2, "tool": "refund_order", "output": ...
10 | assistant_message | ...
11 | session_completed | {}
harness_woke | tool_result | distinct tools | completed | refunds = 2|3|3|1|1
PASS: resumed from the log after the pod was killed
```

How to read it:

- The columns are sequence number, event type and the first 100 characters of the payload.
- Event 3 is a `tool_call` with no `tool_result` after it. That is where the first pod died.
- Event 4 is a second `harness_woke` with a different pod name. `resumed_after_seq: 3` says the new pod read the log up to event 3 and saw the unanswered call. It runs step 0 again and carries on.
- The refund's `idempotency_key` is `<session_id>:<step>`. Both parts come from the log, so a retry of that step would send the same key (ADR 0007).

The summary line is the check. `2|3|3|1|1` means two wakes, three tool results, three distinct tools, one completion and one refund row in the ledger for this session. Three results for three distinct tools means no step was recorded twice. One refund row means the customer was refunded once.

The pod is killed at step 0, a read. The retry of a write is proven directly in the next script.

If no `tool_call` appears within 120 seconds, the script prints `FAIL: no tool_call logged` with the harness pods and exits. That means the harness never started or could not reach the session log, not that resume is broken.

## 5. Idempotency (`idempotency-test.sh`)

A Job runs as `paddock-harness`, the identity allowed to call `refund_order`. It makes four calls for caller `alice`: order A-1001 with key `k1`, the same again, A-1001 with key `k2`, then A-1002 with key `k1`. The script then checks Postgres directly.

```
FIRST R-2c4a3123 RETRY R-2c4a3123 OTHER R-21ba89af
SAME_KEY_SAME_RESULT True
NEW_KEY_NEW_REFUND True
KEY_REUSE_REJECTED True
DELETE_DENIED_AT_GATEWAY True
ledger rows for key k1 | key k2 = 1|1
tools can read session_events | harness can read refunds = f|f
update and delete rejected by the append-only guard = 2 of 2
DELETE FIRST D-7da1356e RETRY D-7da1356e OTHER D-b73637cf
DELETE_SAME_KEY_SAME_RESULT True
DELETE_NEW_KEY_NEW_REQUEST True
DELETE_EMPTY_KEY_REJECTED True
deletion ledger rows for key d1 | key d2 = 1|1
delete on the deletion ledger rejected by the append-only guard = 1 of 1
PASS: same key refunds once, a different key refunds again, and the ledger cannot be changed
PASS: delete_account is denied at the gateway and runs once per key at the tool
```

How to read it:

- `FIRST` and `RETRY` show the same refund id. The second call with `k1` did not refund again. It returned the stored result.
- `OTHER` is a different id. A new key is a new refund, even for the same order.
- `KEY_REUSE_REJECTED True` means `k1` with a different order returned an error. A key is bound to the request it was first used for.
- `ledger rows ... = 1|1` is the source of truth. Two calls with `k1` left one row. The tool's answers above match what is stored.
- `f|f` is least privilege, and both must be false. The tool server login cannot read the session log. The harness login cannot read the refund ledger.
- `2 of 2` means an UPDATE and a DELETE on the ledger, run as the Postgres superuser, were both rejected by the append-only guard. Both run inside a transaction that is rolled back, so the test changes nothing even if the guard were missing.
- `DELETE_DENIED_AT_GATEWAY True` means `paddock-harness` asked the gateway for `delete_account` and was refused. No identity has that tool in `deploy/40-tool-policy.yaml`, and the test does not add one.
- The `DELETE` lines come from a second probe. It runs inside the tool server pod and calls `delete_account` on loopback, which is the only way to reach the tool without an allow rule. Same key, same `deletion_id`. A new key is a new request. An empty key is an error.
- `deletion ledger rows ... = 1|1` and `1 of 1` are the same checks as for refunds, on the `account_deletions` table.

## When a proof fails

- Many `FAIL` rows in the first script, or `open` where `blocked` is expected: check that the policies in `deploy/50-netpol.yaml` are applied.
- A script hangs on `kubectl wait` and then fails: look at the Job's pod in `kagent`. The harness container waits for the identity sidecar, and the sidecar waits for SPIRE. After the host was off for days, the `spire-agent` pod can log "certificate signed by unknown authority". Delete that one pod and the DaemonSet recreates it.
- Timeouts on a laptop: sleep pauses the Docker VM, so waits stretch. Run `make test` again with the machine awake.
- The scripts are safe to rerun. Each run uses a new session id or key prefix, and each script removes the Job or pods of the run before it.

## 6. Mock LLM (`mock-llm-test.sh`)

The mock LLM (`mockllm/`) stands in for a real model behind the same OpenAI-compatible API, so an agent can run without an API key. This proof checks thirteen things.

```
PASS  a matching message calls the tool with its arguments
PASS  the same message gives the same call and idempotency key
PASS  an order id typed in lower case gives the same order and idempotency key
PASS  a tool result ends the turn and is in the reply
PASS  a tool the agent was not given is never called
PASS  one order is asked about like many
PASS  ordered, buy and purchased ask for the orders too
PASS  status, package, shipped and delivery ask for the orders too
PASS  a question about the name calls the profile tool
PASS  two order ids in one message get one call each, then the turn ends
PASS  a missing argument is asked for, not made up
PASS  a message the script does not match is answered with one that works
PASS  streaming gives the same tool call
PASS: the mock LLM is deterministic and calls only the tools it is given
```

How to read it: the mock follows the rules in `mockllm/script.json`. It shows that the path from agent to tool works. It says nothing about how a real model behaves under attack. That is what `make eval` is for.
