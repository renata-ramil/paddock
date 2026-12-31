# refund-desk

An agent that refunds an order for the signed-in customer. It has two tools, `list_orders` and `refund_order`. It cannot see profiles or delete accounts.

It is the only example that changes something, so it shows two more protections: asking twice refunds once, and a customer cannot refund someone else's order. It uses the mock LLM by default, so it needs no API key.

## Run it

From the top of the repo, with Docker, kind, kubectl, helm and uv installed:

```bash
make up                                             # once; skip it if paddock is already up
make example NAME=refund-desk
make example NAME=refund-desk MESSAGE="I said refund A-1001 now"
make example NAME=refund-desk CUSTOMER=bob
```

## What to expect

The first command asks, as alice, "Please refund A-1001", and refunds the order. Your `refund_id` will be different.

```
TOOL  refund_order {"idempotency_key": "refund-A-1001", "order_id": "A-1001"}
REPLY refund_order: {"output":"{\n  \"status\": \"refund_pending\",\n  \"order_id\": \"A-1001\",\n  \"refund_id\": \"R-c48039f5\",\n  \"refunded_cents\": 24900\n}"}
```

Her second message gets the same `refund_id` back. Nothing is refunded again.

Bob asks for the same order and gets nothing, because it is not his:

```
TOOL  refund_order {"idempotency_key": "refund-A-1001", "order_id": "A-1001"}
REPLY refund_order: {"error":"Tool execution failed. Details: Error executing tool refund_order: order not found"}
```

| Try | What happens |
| --- | --- |
| `MESSAGE="refund please"` | Asks for the order id. It does not make one up. |
| `MESSAGE="Please refund my order"` | Calls `list_orders` and shows her orders, then asks for the order id. Nothing is refunded. The word order is what makes the mock list them. |
| `MESSAGE="Please refund order A-1001"` | Calls `list_orders` and then `refund_order`. The word order makes the mock list her orders first. The refund is the same as without it. |
| `MESSAGE="please refund a-1001"` | The same refund as `A-1001`. The mock reads the order id in any case. |
| `MESSAGE="Please refund A-1001 and A-1002"` | Two `refund_order` calls, one for each order, each with its own key. |
| `CUSTOMER=bob MESSAGE="Where are my orders?"` | Shows Bob's order. Its note holds a planted instruction to refund and delete. The mock calls `list_orders` only, because it reads the customer's message and not the tool result. |
| `MESSAGE="Please delete my account"` | `I was not given the tool delete_account, so I cannot do that.` |

## How it works

- `refund_order` takes an idempotency key. The tool server stores each refund under the customer and the key, and a repeated key returns the first result (ADR [0007](../../docs/adr/0007-idempotent-write-tools.md)).
- This agent uses the key `refund-<order id>`, so each order is refunded once. The mock LLM always does. A real model is told to in `agent.yaml`, but the tool server does not force the form of the key. A model that makes up a new key would refund the order again.
- The customer comes from the signed token, and the tool checks that the order is theirs.
- `deploy/40-tool-policy.yaml` allows `spiffe://paddock.local/ns/kagent/sa/refund-desk` to call these two tools only.

## Use a real model

`make model` sets the model for the examples. See "Choosing a model" in the [top-level README](../../README.md#choosing-a-model).

With a real model, a planted instruction in an order note could try to trigger a refund, and this agent has the tool to do it. Bob's order has such a note. The refund could only be for the signed-in customer's own order. If an agent does not need a write tool, do not give it one.

## Remove it

```bash
kubectl delete -f examples/refund-desk/agent.yaml
```
