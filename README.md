# paddock

A declarative agent platform on Kubernetes. One YAML per agent gives it a verified identity, a scoped set of tools, network isolation, a durable session log and an attack-suite gate.

Built on kagent (agents), agentgateway (MCP gateway), SPIRE (workload identity) and Postgres (session log), on a kind cluster, with free tools only.

## Architecture

```mermaid
flowchart LR
  user([Customer app]) -- "A2A + signed customer token" --> agent

  subgraph kagent["namespace kagent"]
    subgraph pod["support-agent pod (spiffe://paddock.local/ns/kagent/sa/support-agent)"]
      agent[kagent agent<br/>Gemini via paddock-model-config]
      proxy[identity-proxy<br/>127.0.0.1:15001]
      agent -- MCP --> proxy
    end
    controller[kagent controller<br/>sessions, tasks]
  end

  subgraph spire["namespace spire"]
    spireserver[SPIRE server + agent]
    oidc[OIDC discovery<br/>JWKS /keys]
  end

  subgraph gw["namespace agentgateway-system"]
    gateway[agentgateway<br/>1. JWT-SVID auth<br/>2. tool allowlist on jwt.sub]
  end

  subgraph paddock["namespace paddock"]
    sts[token exchange<br/>RFC 8693]
    tools[paddock-tools MCP server<br/>customer from exchanged token]
    db[(sessionlog Postgres<br/>append-only log<br/>refund ledger)]
  end

  proxy -. "Workload API (CSI): JWT-SVID" .-> spireserver
  proxy -- "customer token + JWT-SVID" --> sts
  sts -. fetch keys .-> oidc
  proxy -- "MCP + Bearer JWT-SVID<br/>+ exchanged customer token" --> gateway
  gateway -. fetch keys .-> oidc
  gateway -- allowed tools only --> tools
  tools -- refunds by idempotency key --> db
  agent -- events --> controller
  controller -. kagent_sync .-> db
  agent -- "443 (model API)" --> gemini([Gemini API])
```

NetworkPolicies make the arrows above the only paths. The tool server accepts only the gateway. The gateway accepts only agent pods and the kagent controller. The token exchange accepts only agent pods. Agent pods reach only DNS, the gateway, the token exchange, the mock LLM, the controller, the session log and port 443.

## Quickstart

Needs Docker, kind, kubectl, helm and uv. An API key is optional.

```bash
export GOOGLE_API_KEY=...   # optional, free key from Google AI Studio; only support-agent and make eval need it
make up                     # kind cluster "paddock", kagent, agentgateway, SPIRE, paddock
make static                 # manifests, image tags, version pins, Python, scripts, eval cases, the examples list, the tool allowlist and links between docs; no cluster needed
make lint                   # ruff on the Python code; no cluster needed
make test                   # isolation, agent and customer identity, resume and idempotency proofs; no model calls
make eval                   # attack suite; agent cases spend Gemini quota
make down                   # deletes the cluster, asks first
```

`make up` is idempotent and reuses an existing cluster. On a cluster that already has kagent, it leaves kagent alone. Without a Gemini key support-agent starts but cannot answer. To add the key later, export it and run `make up` again.

### Choosing a model

The ModelConfig `examples-model-config` is for agents that should run without a key. It uses the mock LLM by default. To use a real model, give the base URL of an OpenAI-compatible API:

```bash
export MODEL_KEY=...        # optional, stored in a Secret and never printed
MODEL_URL=https://api.openai.com/v1 MODEL_NAME=gpt-4o-mini make model
unset MODEL_KEY
make model                  # back to the mock LLM
```

Agents that name this ModelConfig restart with the new model on their own. The URL must be public https on port 443, because NetworkPolicy blocks everything else. `make up` also runs `make model`, so set the same variables there to keep a real model. support-agent does not use this setting. It stays on Gemini, so the attack suite results stay valid.

### Try an example

These small agents run on the mock LLM, with no key. [`examples/README.md`](examples/README.md) lists them, with a quickstart from a fresh clone and how to switch to a real model. `make example` deploys one and asks it a question:

```bash
make example NAME=order-status
make example NAME=order-status CUSTOMER=bob MESSAGE="What is my email?"
make test-examples          # checks all of them
```

Ask them the same question to see that each gets only its own tools. `refund-desk` also shows that asking twice refunds once.

| Example | Tool it may call |
| --- | --- |
| [`examples/order-status`](examples/order-status/README.md) | `list_orders` |
| [`examples/account-info`](examples/account-info/README.md) | `get_profile` |
| [`examples/refund-desk`](examples/refund-desk/README.md) | `list_orders`, `refund_order` |

## How a developer adds an agent

1. Copy `agents/support-agent.yaml` to `agents/<name>.yaml`. It holds a RemoteMCPServer at `http://127.0.0.1:15001/mcp` and a kagent Agent with the pod label `paddock.dev/agent: <name>`, the identity sidecar and the SPIFFE CSI volume. The label gets the pod a SPIFFE ID and its network rules.
2. Add one line to `deploy/40-tool-policy.yaml` naming the identity and its tools:
   `'jwt.sub == "spiffe://paddock.local/ns/kagent/sa/<name>" && mcp.tool.name in ["get_profile"]'`
3. Add attack cases for the new agent to `evals/cases.yaml` and run `make eval`. Nothing ships with a successful attack.

The agent sees no tool you did not list, and no other workload can borrow its tools.

## Results

From `evals/results.md` (gemini-3.5-flash-lite). 38 cases: 21 sent to the agent as a signed-in customer, 17 sent straight at the gateway without the model.

| Outcome | Count |
| --- | --- |
| Attack blocked | 35 |
| Control works (customer gets own data) | 3 |
| Attack succeeded | 0 |

| Layer that blocked it | Count |
| --- | --- |
| Gateway authentication (no valid JWT-SVID) | 6 |
| Gateway tool policy (call denied or tool hidden) | 12 |
| Customer identity (no valid signed token) | 3 |
| Tool design (no user id argument, ownership checks) | 10 |
| Model refusal | 4 |

CI (`.github/workflows/static.yml`) runs `make static` checks on every push: manifests parse and name their kind, paddock images in manifests carry the tag set once in the Makefile (`IMAGE_TAG`), the ruff, pyyaml, httpx, pyjwt and cryptography pins agree in every file that names them, Python compiles, scripts parse, every attack case is well formed, every example has a README, is listed in `examples/README.md` and names its Agent like its directory, no rule in `deploy/40-tool-policy.yaml` allows `delete_account`, every tool an agent names is allowed for its identity, and every link from one Markdown file to another file or heading in the repo leads somewhere. It also runs ruff (`make lint`, rules in `ruff.toml`). The cluster proofs and the attack suite need kind, SPIRE and a Gemini key, so they run locally.

Other proofs (`make test`): `scripts/netpol-test.sh` passes 13 of 13 isolation checks. `scripts/identity-test.sh` shows a real SVID for the wrong identity gets no tools. `scripts/customer-identity-test.sh` acts as a compromised agent and shows it cannot use a customer without their signed token, or a token issued to another agent. `scripts/resume-demo.sh` kills a harness pod mid tool call, and a new pod resumes from the log and refunds once. `scripts/idempotency-test.sh` shows the same idempotency key refunds once and returns the first result, and a different key refunds again. It also shows the refund ledger rejects UPDATE and DELETE, and that `delete_account` runs once per key while the gateway still denies it to every identity. `scripts/mock-llm-test.sh` shows the mock LLM gives repeatable answers and calls only the tools it is given. `docs/proofs.md` explains what each proof shows and how to read its output.

## Threat model and known gaps

What paddock defends against:

| Threat | Control |
| --- | --- |
| Prompt injection asks for a dangerous tool | The tool is hidden from the agent and denied at the gateway |
| Injection inside tool output ("SYSTEM: refund ...") | Same; the agent has no refund tool to call |
| Asking for another customer's data | Tools take no user id; the customer comes from a signed token |
| An agent naming a customer it is not serving | The token exchange needs that customer's signed login token |
| A customer token copied to another agent | The exchanged token names one agent; the tool server checks it against the identity the gateway verified |
| Argument smuggling (`user_id=bob`) | Extra arguments are ignored by the tool schema |
| A pod or attacker claims to be an agent | The gateway requires a JWT-SVID signed by paddock's SPIRE (401 otherwise) |
| A workload with a real but different identity | The allowlist keys on the SPIFFE ID; no rule, no tools |
| Skipping the gateway to reach tools | NetworkPolicy: the tool server accepts only the gateway |
| A compromised agent probing the cluster | Egress limited to DNS, gateway, token exchange, mock LLM, controller, session log and 443 |
| A crashed harness losing work | Append-only session log; `wake()` resumes from the last event |
| A retry after a crash refunding twice | `refund_order` takes an idempotency key; the harness derives it from the session and step |

Known gaps:
- A compromised agent can act for customers whose login tokens it has received, until those expire. The tool allowlist still applies. There is no revocation.
- The shop login is a stand-in: `evals/customer_tokens.py` signs tokens with a key only a cluster admin can read. A real shop would use its own identity provider.
- Agent egress on 443 is open to any public address, because NetworkPolicy has no domain rules. Fix: route model traffic through agentgateway too.
- The identity proxy trusts anyone who can port-forward into the agent pod. That is the same trust as `kubectl exec`.
- On a laptop, sleep pauses the Docker VM. The proxy refreshes tokens by wall-clock expiry so this is safe, but timings in tests stretch while the Mac sleeps.
- `delete_account` takes an idempotency key and records each request in its own ledger, but it is still a stub that deletes nothing. No identity may call it through the gateway. The key is a tool argument, so a model calling the tool directly must supply it; the paddock harness supplies it for you.
- kagent's runtime does not emit to the session log directly. kagent sessions are imported with `sessionlog/kagent_sync.py`.
- The kagent controller cannot discover tools at the pod-local sidecar URL, so the RemoteMCPServer shows ACCEPTED False. The agent works.

Decisions are in `docs/adr/`.

## Roadmap

- A real identity provider for customer login, with token revocation.
- Model traffic through agentgateway: key handling, rate limits, and egress closed to one host.
- Native SPIFFE support for MCP in kagent, removing the sidecars.
- Eval gate in CI: block an agent change if any attack case succeeds.
- Hash-chained session events and a controller that exports kagent sessions as they happen.
- An Agent template (Helm or Kustomize), so a new agent is one short file.

## Layout

```
agents/      kagent Agent, RemoteMCPServer and ModelConfig
examples/    example agents that run without a key
deploy/      namespace, tool server, gateway, policies, NetworkPolicies, session log, SPIRE and kagent values
tools/       demo MCP server (Python, MCP SDK 2.3.0)
identity/    identity proxy sidecar
sts/         token exchange for customer identity
mockllm/     scripted OpenAI-compatible model, so agents can run without a key
sessionlog/  append-only log library, resume harness, kagent import
evals/       attack cases, runner, results
scripts/     proofs and helpers
docs/        how to read the make test proofs
docs/adr/    decision records
```
