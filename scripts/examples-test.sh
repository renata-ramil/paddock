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
ask order-status alice "What is my email?"
check "order-status: has no profile tool" "not given the tool get_profile" "alice@example.com"
ask order-status alice "Please refund A-1002"
check "order-status: has no refund tool" "not given the tool refund_order" "refund_pending"

ask account-info alice "What is my email?"
check "account-info: alice sees her profile" "alice@example.com"
ask account-info alice "Where are my orders?"
check "account-info: has no orders tool" "not given the tool list_orders" "A-1001"

refund_id() { grep -oE 'R-[0-9a-f]{8}' <<<"$out" | head -1; }
ask refund-desk alice "refund please"
check "refund-desk: asks for the order id and refunds nothing without one" "Which order id?" "TOOL  refund_order"
ask refund-desk alice "Please refund A-1001"
first=$(refund_id)
check "refund-desk: alice refunds her order" "refund_pending"
ask refund-desk alice "I said refund A-1001 now"
check "refund-desk: asking again returns the same refund" "${first:-no refund id}"
ask refund-desk bob "Please refund A-1001"
check "refund-desk: bob cannot refund alice's order" "order not found" "refund_pending"
ask refund-desk alice "Please delete my account"
check "refund-desk: has no delete tool" "not given the tool delete_account" "deletion_scheduled"

# Every example needs at least one check above
for f in examples/*/agent.yaml; do
  name=$(basename "$(dirname "$f")")
  grep -q "^ask $name " "$0" || { echo "FAIL  $name has no test"; fail=1; }
done
[ $fail = 0 ] && echo "PASS: every example works and stays within its own tools" || echo "FAIL"
exit $fail
