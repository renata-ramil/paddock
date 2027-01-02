# Examples

Three small agents you can run and test. They use the mock LLM by default, so they need no API key. Each one has its own identity and its own short list of tools.

| Example | What it does | Tools it may call | What it shows |
| --- | --- | --- | --- |
| [`order-status`](order-status/README.md) | Tells the customer what they ordered | `list_orders` | An agent sees only the tool it was given |
| [`account-info`](account-info/README.md) | Tells the customer their name, email and tier | `get_profile` | A different agent gets a different tool, and the gateway enforces it |
| [`refund-desk`](refund-desk/README.md) | Refunds an order | `list_orders`, `refund_order` | Asking twice refunds once, and a customer cannot refund someone else's order |

No example may call `delete_account`. No identity may.

## Quickstart from a fresh clone

Needs Docker, kind, kubectl, helm and uv.

```bash
git clone https://github.com/renata-ramil/paddock.git
cd paddock
make up                             # kind cluster "paddock" with everything in it; no key needed
make example NAME=order-status      # deploys the agent and asks it a question
make test-examples                  # deploys and checks all three
```

`make up` takes a few minutes the first time. Without a Gemini key `support-agent` starts but cannot answer. The examples do not use it.

## Ask your own questions

```bash
make example NAME=order-status
make example NAME=order-status CUSTOMER=bob
make example NAME=account-info MESSAGE="Show my profile and my orders"
make example NAME=refund-desk MESSAGE="Please refund A-1001"
```

- `NAME` is a directory here. Any other name, or none, stops with the list of examples before anything is deployed.
- `CUSTOMER` is alice (default), bob or carol. The script signs a login token for that customer. The agent cannot name a customer on its own. Any other name stops with a message before anything is deployed.
- `MESSAGE` is what to ask. Each example has a default.

The output shows each tool call and the reply:

```
ASK   order-status, as alice: Where are my orders?
TOOL  list_orders {}
REPLY list_orders: {"output":{"result":[{"amount_cents":24900,"item":"Noise cancelling headphones", ...
```

Ask for something the agent has no tool for and the mock says so:

```
I was not given the tool get_profile, so I cannot do that.
```

Ask something the mock has no rule for and it names a message that works for that agent:

```
REPLY I am a scripted mock model and nothing in my script matches that. Try: "Where are my orders?".
```

## What the mock LLM does

The mock is a small server in the cluster with an OpenAI-compatible API (`mockllm/`). It reads the message, picks a tool by keywords from `mockllm/script.json`, and repeats the tool result as the reply. The keywords are plain words such as order, orders, email and refund. It calls only tools the agent was offered. The same question gives the same answer every time, which is why `make test-examples` can check exact text.

It does not reason. To see how a real model behaves with the same tools and limits, switch the model.

## Use a real model

One setting covers all the examples. Give the base URL of an OpenAI-compatible API and a model name. The key is optional.

```bash
export MODEL_KEY=...                # optional; stored in a Secret and never printed
MODEL_URL=https://api.openai.com/v1 MODEL_NAME=gpt-4o-mini make model
make example NAME=order-status
```

Go back to the mock:

```bash
unset MODEL_KEY
make model
```

- The example agents restart with the new model on their own.
- The URL must be public https on port 443. NetworkPolicy blocks everything else from agent pods.
- A URL that is not https on port 443, a URL with no `MODEL_NAME`, or a name or key with no URL stops with a message. The model stays as it was. `make test-examples` checks this.
- `make up` also runs `make model`. Set the same variables there to keep a real model.
- `make test-examples` expects the mock and stops with a message if a real model is set. A real model words its answers differently.
- `support-agent` does not use this setting. It stays on Gemini.

The access limits do not depend on the model. The gateway hides and refuses tools by the agent's identity, whatever the model asks for.

## Add your own

1. Copy an example directory and replace the old name everywhere in `agent.yaml`: the Agent, its two `paddock.dev/agent` labels and the RemoteMCPServer.
2. Add one line for its identity and tools to `deploy/40-tool-policy.yaml`.
3. Add a row to the table above, and checks to `scripts/examples-test.sh`. `make static` fails if an example has no README, is missing from this page, still carries a name from the example it was copied from, or names a tool that step 2 did not allow. `make test-examples` fails if it has no test.

## Remove them

```bash
kubectl delete -f examples/order-status/agent.yaml -f examples/account-info/agent.yaml -f examples/refund-desk/agent.yaml
```
