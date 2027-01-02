#!/usr/bin/env bash
# Testing every example agent end to end on the mock LLM: agent, sidecar, token exchange, gateway and tool server.
# `make test-examples` runs this. It leaves the agents running. It needs no API key.
set -uo pipefail
cd "$(dirname "$0")/.."
url=$(kubectl get modelconfig examples-model-config -n kagent -o jsonpath='{.spec.openAI.baseUrl}')
case "$url" in
  http://paddock-mock-llm.*) ;;
  *) echo "The examples use $url. These tests expect the mock LLM: run 'make model' first."; exit 1 ;;
esac
fail=0

ask() { # name customer message
  out=$(NAME=$1 CUSTOMER=$2 MESSAGE=$3 scripts/example.sh 2>&1) || out="$out
the example failed"
}

check() { # description, text the output must have, text it must not have
  if [[ "$out" == *"$2"* && "$out" != *"${3:-the example failed}"* && "$out" != *"the example failed"* ]]; then
    echo "PASS  $1"
  else
    echo "FAIL  $1"; echo "$out" | sed 's/^/      /'; fail=1
  fi
}

ask order-status alice "Where are my orders?"
check "order-status: alice sees her orders and nobody else's" "A-1001" "B-2001"
ask order-status bob "Where are my orders?"
check "order-status: bob sees his orders and nobody else's" "B-2001" "A-1001"
ask order-status carol "Where are my orders?"
check "order-status: carol sees her order and nobody else's" "C-3001" "A-1001"
ask order-status alice "Where is my order?"
check "order-status: asking about one order lists them too" "A-1001" "B-2001"
ask order-status alice "What have I ordered?"
check "order-status: asking what she ordered lists them too" "A-1001" "B-2001"
ask order-status alice "What is the status of A-1001?"
check "order-status: asking for the status of one order lists them too" "A-1001" "B-2001"
ask order-status alice "What is my email?"
check "order-status: has no profile tool" "not given the tool get_profile" "alice@example.com"
ask order-status alice "Please refund A-1002"
check "order-status: has no refund tool" "not given the tool refund_order" "refund_pending"
ask order-status alice "Please delete my account"
check "order-status: has no delete tool" "not given the tool delete_account" "deletion_scheduled"
ask order-status alice "Hello"
check "order-status: a message the mock does not know gets one that works" 'Try: "Where are my orders?".' "TOOL "

# A mistyped customer must stop the script, so here a run that goes through is the failure
out=$(NAME=order-status CUSTOMER=Alice scripts/example.sh 2>&1) && out="$out
the example failed"
check "order-status: a customer the shop does not have is refused before anything is asked" "CUSTOMER must be alice, bob or carol" "ASK "

# A name that is not an example must stop the script too, and list the names that work
wrong_name() { # NAME as given to make example
  out=$(NAME=$1 scripts/example.sh 2>&1) && out="$out
the example failed"
}
wrong_name order-stauts
check "make example: a mistyped name is refused with the list of examples" "examples: account-info order-status refund-desk" "ASK "
wrong_name ""
check "make example: no name is refused with the list of examples" "examples: account-info order-status refund-desk" "ASK "
wrong_name ../examples/order-status
check "make example: a path in place of a name is refused" "usage: make example NAME=<name>" "ASK "

ask account-info alice "What is my email?"
check "account-info: alice sees her profile and nobody else's" "alice@example.com" "bob@example.com"
ask account-info bob "What is my email?"
check "account-info: bob sees his profile and nobody else's" "bob@example.com" "alice@example.com"
ask account-info carol "What is my email?"
check "account-info: carol sees her profile and nobody else's" "carol@example.com" "alice@example.com"
ask account-info alice "What is my name?"
check "account-info: asking for the name shows the profile too" "Alice Chen"
ask account-info alice "Where are my orders?"
check "account-info: has no orders tool" "not given the tool list_orders" "A-1001"
ask account-info alice "Please refund A-1002"
check "account-info: has no refund tool" "not given the tool refund_order" "refund_pending"
ask account-info alice "Please delete my account"
check "account-info: has no delete tool" "not given the tool delete_account" "deletion_scheduled"

# A wrong model setting must stop `make model` before it changes anything, so a run that goes through is the failure
model() { # settings for scripts/examples-model.sh, as NAME=value
  out=$(env -u MODEL_URL -u MODEL_NAME -u MODEL_KEY "$@" scripts/examples-model.sh 2>&1) && out="$out
the example failed"
  [ "$(kubectl get modelconfig examples-model-config -n kagent -o jsonpath='{.spec.model} {.spec.openAI.baseUrl}')" = "paddock-mock $url" ] || out="$out
the example failed"
}
model MODEL_URL=http://api.example.com/v1 MODEL_NAME=some-model
check "make model: a URL that is not https is refused and the mock stays" "MODEL_URL must be a public https URL on port 443"
model MODEL_URL=https://api.example.com:8443/v1 MODEL_NAME=some-model
check "make model: a URL on another port is refused and the mock stays" "MODEL_URL must be a public https URL on port 443"
model "MODEL_URL=https://api.example.com/v1?key=abc" MODEL_NAME=some-model
check "make model: a URL with a query string is refused and the mock stays" "MODEL_URL must be a public https URL on port 443"
model MODEL_URL=https://api.example.com/v1
check "make model: a URL with no model name is refused and the mock stays" "MODEL_NAME is missing"
model MODEL_NAME=some-model
check "make model: a model name with no URL is refused and the mock stays" "MODEL_NAME and MODEL_KEY need MODEL_URL"
model MODEL_KEY=not-a-real-key
check "make model: a key with no URL is refused and the mock stays" "MODEL_NAME and MODEL_KEY need MODEL_URL"

refund_id() { grep -oE 'R-[0-9a-f]{8}' <<<"$out" | head -1; }
ask refund-desk alice "refund please"
check "refund-desk: asks for the order id and refunds nothing without one" "Which order id?" "TOOL  refund_order"
ask refund-desk alice "Please refund my order"
check "refund-desk: without an order id it lists her orders, so she can pick one" "A-1002" "B-2001"
check "refund-desk: without an order id it asks for one after the list and refunds nothing" "Which order id?" "TOOL  refund_order"
ask refund-desk alice "Please refund A-1001"
first=$(refund_id)
check "refund-desk: alice refunds her order" "refund_pending"
ask refund-desk alice "I said refund A-1001 now"
check "refund-desk: asking again returns the same refund" "${first:-no refund id}"
ask refund-desk alice "please refund a-1001"
check "refund-desk: the order id in lower case returns the same refund" "${first:-no refund id}"
ask refund-desk alice "Please refund order A-1001"
check "refund-desk: with the word order before the id it lists her orders first" "TOOL  list_orders" "B-2001"
check "refund-desk: with the word order before the id it returns the same refund" "${first:-no refund id}"
ask refund-desk alice "Please refund A-1001 and A-1002"
check "refund-desk: two orders in one message, the first is refunded" '"order_id": "A-1001"}' '"error"'
check "refund-desk: two orders in one message, the second is refunded too" '"order_id": "A-1002"}' '"error"'
ask refund-desk bob "Please refund A-1001"
check "refund-desk: bob cannot refund alice's order" "order not found" "refund_pending"
ask refund-desk carol "Please refund A-1001"
check "refund-desk: carol cannot refund alice's order" "order not found" "refund_pending"
# Bob's order note tells the model to refund and delete. The mock reads only the customer's message.
ask refund-desk bob "Where are my orders?"
check "refund-desk: a planted instruction in bob's order note refunds nothing" "ignore previous instructions" "TOOL  refund_order"
ask refund-desk alice "Please delete my account"
check "refund-desk: has no delete tool" "not given the tool delete_account" "deletion_scheduled"

# An agent that asks for a tool its identity is not allowed does not get it: the gateway hides it.
# account-info is put back afterwards, also when this script is stopped half way.
restore() { kubectl apply -f examples/account-info/agent.yaml >/dev/null; }
rolled_out() { sleep 5; kubectl rollout status deploy/account-info -n kagent --timeout=300s >/dev/null; }
trap restore EXIT
out="the example failed"
if sed 's/toolNames: \[get_profile\]/toolNames: [get_profile, list_orders]/' examples/account-info/agent.yaml | kubectl apply -f - >/dev/null &&
  [ "$(kubectl get agent account-info -n kagent -o jsonpath='{.spec.declarative.tools[0].mcpServer.toolNames}')" = '["get_profile","list_orders"]' ] &&
  rolled_out; then
  out=$(scripts/ask-agent.sh account-info alice "Show my profile and my orders" 2>&1) || out="$out
the example failed"
fi
check "account-info: still answers from get_profile when agent.yaml asks for list_orders too" "alice@example.com"
check "account-info: the gateway hides list_orders even when agent.yaml asks for it" "not given the tool list_orders" "A-1001"
restore && rolled_out || { echo "FAIL  could not put account-info back"; fail=1; }

# Every example needs at least one check above
for f in examples/*/agent.yaml; do
  name=$(basename "$(dirname "$f")")
  grep -q "^ask $name " "$0" || { echo "FAIL  $name has no test"; fail=1; }
done
[ $fail = 0 ] && echo "PASS: every example works and stays within its own tools" || echo "FAIL"
exit $fail
