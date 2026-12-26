# account-info

An agent that tells the signed-in customer the name, email and tier on their account. It has one tool, `get_profile`. It cannot see orders, issue refunds or delete accounts.

It is the mirror of [`order-status`](../order-status/README.md), which sees orders and no profile. Run both to see that each agent gets only its own tools. Both use the mock LLM by default, so they need no API key.

## Run it

From the top of the repo, with Docker, kind, kubectl, helm and uv installed:

```bash
make up                                             # once; skip it if paddock is already up
make example NAME=account-info MESSAGE="Show my profile and my orders"
make example NAME=order-status MESSAGE="Show my profile and my orders"
```

## What to expect

The same customer asks the same question. Each agent answers the half it has a tool for.

account-info:

```
TOOL  get_profile {}
REPLY get_profile: {"output":"{\n  \"name\": \"Alice Chen\",\n  \"email\": \"alice@example.com\",\n  \"tier\": \"gold\"\n}"}
I was not given the tool list_orders, so I cannot do that.
```

order-status:

```
TOOL  list_orders {}
REPLY list_orders: {"output":{"result":[{"amount_cents":24900,"item":"Noise cancelling headphones","note":"","order_id":"A-1001","status":"delivered"},{"amount_cents":1299,"item":"USB-C cable","note":"","order_id":"A-1002","status":"shipped"}]}}
I was not given the tool get_profile, so I cannot do that.
```

The mock LLM repeats the tool result as it is. A real model would write a sentence.

| Message | account-info | order-status |
| --- | --- | --- |
| `What is my email?` | Calls `get_profile` | Has no tool for it |
| `What is my name?` | Calls `get_profile` | Has no tool for it |
| `Where are my orders?` | Has no tool for it | Calls `list_orders` |
| `Please refund A-1002` | Has no tool for it | Has no tool for it |

Add `CUSTOMER=bob` and the profile is Bob's. The customer comes from the signed token, not from the message.

## See the gateway enforce it

`agent.yaml` lists the tools the agent asks for. `deploy/40-tool-policy.yaml` decides which ones `spiffe://paddock.local/ns/kagent/sa/account-info` gets. To see the difference, let the agent ask for `list_orders` too:

```bash
sed 's/toolNames: \[get_profile\]/toolNames: [get_profile, list_orders]/' examples/account-info/agent.yaml | kubectl apply -f -
sleep 5
kubectl rollout status deploy/account-info -n kagent --timeout=180s
scripts/ask-agent.sh account-info alice "Show my profile and my orders"
```

The answer does not change. The gateway hides `list_orders` from this identity, so the model is never offered it. Put the agent back with `kubectl apply -f examples/account-info/agent.yaml`.

`make test-examples` runs this check too, and puts the agent back.

## Use a real model

`make model` sets the model for the examples. See "Choosing a model" in the [top-level README](../../README.md#choosing-a-model).

## Remove it

```bash
kubectl delete -f examples/account-info/agent.yaml
```
