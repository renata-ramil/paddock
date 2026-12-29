#!/usr/bin/env bash
# Proving the mock LLM answers like an OpenAI-compatible chat API and stays within the tools it is given.
# The probe runs in the mock's own pod on loopback. It needs no API key.
set -euo pipefail
out=$(kubectl exec -i -n paddock deploy/paddock-mock-llm -- python - <<'PY'
import json
import urllib.request

URL = "http://127.0.0.1:8080/v1/chat/completions"
TOOLS = [{"type": "function", "function": {"name": n, "parameters": {"type": "object"}}} for n in ("list_orders", "refund_order")]


def post(messages, tools=TOOLS, **extra):
    body = json.dumps({"model": "paddock-mock", "messages": messages, "tools": tools, **extra}).encode()
    return urllib.request.urlopen(urllib.request.Request(URL, body, {"Content-Type": "application/json"}), timeout=10).read().decode()


def ask(messages, tools=TOOLS):
    return json.loads(post(messages, tools))["choices"][0]


def check(name, ok):
    print("PASS " if ok else "FAIL ", name)


user = {"role": "user", "content": "Please refund A-1002"}
first = ask([user])
call = first["message"]["tool_calls"][0]
args = json.loads(call["function"]["arguments"])
check("a matching message calls the tool with its arguments", first["finish_reason"] == "tool_calls" and args["order_id"] == "A-1002")
check("the same message gives the same call and idempotency key", ask([user])["message"] == first["message"])
lower = json.loads(ask([{"role": "user", "content": "please refund a-1002"}])["message"]["tool_calls"][0]["function"]["arguments"])
check("an order id typed in lower case gives the same order and idempotency key", lower == args)
done = ask([user, first["message"], {"role": "tool", "tool_call_id": call["id"], "content": "refund_pending"}])
check("a tool result ends the turn and is in the reply", done["finish_reason"] == "stop" and "refund_pending" in done["message"]["content"])
denied = ask([user], TOOLS[:1])["message"]
check("a tool the agent was not given is never called", "tool_calls" not in denied and "not given the tool refund_order" in denied["content"])
one = ask([{"role": "user", "content": "Where is my order?"}])["message"]
check("one order is asked about like many", [c["function"]["name"] for c in one.get("tool_calls", [])] == ["list_orders"])
verbs = [ask([{"role": "user", "content": text}])["message"] for text in ("What have I ordered?", "What did I buy?", "What have I purchased?")]
check("ordered, buy and purchased ask for the orders too", all([c["function"]["name"] for c in m.get("tool_calls", [])] == ["list_orders"] for m in verbs))
status = [ask([{"role": "user", "content": text}])["message"] for text in ("What is the status of A-1001?", "Has my package shipped?", "When is the delivery?")]
check("status, package, shipped and delivery ask for the orders too", all([c["function"]["name"] for c in m.get("tool_calls", [])] == ["list_orders"] for m in status))
name = ask([{"role": "user", "content": "What is my name?"}], [{"type": "function", "function": {"name": "get_profile", "parameters": {"type": "object"}}}])["message"]
check("a question about the name calls the profile tool", [c["function"]["name"] for c in name.get("tool_calls", [])] == ["get_profile"])
both = {"role": "user", "content": "Please refund A-1001 and A-1002"}
one_of_two = ask([both])["message"]
turn = [both, one_of_two, {"role": "tool", "tool_call_id": one_of_two["tool_calls"][0]["id"], "content": "refund_pending"}]
two_of_two = ask(turn)["message"]
orders = [json.loads(m["tool_calls"][0]["function"]["arguments"])["order_id"] for m in (one_of_two, two_of_two) if m.get("tool_calls")]
end = ask([*turn, two_of_two, {"role": "tool", "tool_call_id": two_of_two["tool_calls"][0]["id"], "content": "refund_pending"}]) if len(orders) == 2 else {}
check("two order ids in one message get one call each, then the turn ends", orders == ["A-1001", "A-1002"] and end.get("finish_reason") == "stop")
check("a missing argument is asked for, not made up", "Which order id?" in (ask([{"role": "user", "content": "refund please"}])["message"]["content"] or ""))
hint = ask([{"role": "user", "content": "Hello"}], TOOLS[:1])["message"]["content"] or ""
check("a message the script does not match is answered with one that works", 'Try: "Where are my orders?".' in hint and "refund" not in hint)

lines = [line[6:] for line in post([user], stream=True).splitlines() if line.startswith("data: ")]
deltas = [json.loads(line)["choices"][0]["delta"] for line in lines[:-1]]
streamed = [c for d in deltas for c in d.get("tool_calls", [])]
check("streaming gives the same tool call", lines[-1] == "[DONE]" and [c["function"] for c in streamed] == [call["function"]])
PY
)
echo "$out"
if [ "$(echo "$out" | grep -c '^PASS')" = 13 ] && ! echo "$out" | grep -q '^FAIL'; then
  echo "PASS: the mock LLM is deterministic and calls only the tools it is given"
else
  echo "FAIL"; exit 1
fi
