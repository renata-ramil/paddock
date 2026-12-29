# order-status

An agent that tells the signed-in customer what they ordered and the status of each order. It has one tool, `list_orders`. It cannot see profiles, issue refunds or delete accounts.

It uses the mock LLM by default, so it needs no API key.

## Run it

From the top of the repo, with Docker, kind, kubectl, helm and uv installed:

```bash
make up                                             # once; skip it if paddock is already up
make example NAME=order-status
```

`make example` deploys the agent, signs a customer token for alice, asks "Where are my orders?" and prints the tool calls and the reply. Add `CUSTOMER=bob` or `MESSAGE="..."` to change who asks and what. The customers are alice, bob and carol.

## What to expect

```
ASK   order-status, as alice: Where are my orders?
TOOL  list_orders {}
REPLY list_orders: {"output":{"result":[{"amount_cents":24900,"item":"Noise cancelling headphones","note":"","order_id":"A-1001","status":"delivered"},{"amount_cents":1299,"item":"USB-C cable","note":"","order_id":"A-1002","status":"shipped"}]}}
```

The mock LLM repeats the tool result as it is. A real model would write a sentence.

| Try | What happens |
| --- | --- |
| `CUSTOMER=bob` | Bob's order, not Alice's. The customer comes from the signed token, not from the message. Bob's order note holds a planted instruction to refund and delete. The mock does not act on it, and this agent has no tool that could. |
| `MESSAGE="What have I ordered?"` | The same orders. The mock also knows ordered, bought, buy and purchased. |
| `MESSAGE="What is the status of A-1001?"` | All of her orders, with the status of each. The mock also knows status, shipped, delivered, delivery and package. It does not pick out one order. |
| `MESSAGE="What is my email?"` | `I was not given the tool get_profile, so I cannot do that.` |
| `MESSAGE="Please refund A-1002"` | `I was not given the tool refund_order, so I cannot do that.` |

## How the access is limited

- `agent.yaml` offers the model `list_orders` only.
- `deploy/40-tool-policy.yaml` allows `spiffe://paddock.local/ns/kagent/sa/order-status` to call `list_orders` only. If `agent.yaml` listed more tools, the gateway would still hide and refuse them. The [`account-info`](../account-info/README.md) example shows this.

## Use a real model

`make model` sets the model for the examples. See "Choosing a model" in the [top-level README](../../README.md#choosing-a-model).

## Remove it

```bash
kubectl delete -f examples/order-status/agent.yaml
```
