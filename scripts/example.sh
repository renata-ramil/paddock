#!/usr/bin/env bash
# Deploying one example agent and asking it a question. `make example NAME=order-status` runs this.
#   NAME      a directory in examples/
#   CUSTOMER  alice (default), bob or carol
#   MESSAGE   what to ask; each example has a default
set -euo pipefail
cd "$(dirname "$0")/.."
name=${NAME:-}
if [ -z "$name" ] || [[ "$name" == */* ]] || [ ! -f "examples/$name/agent.yaml" ]; then
  echo "usage: make example NAME=<name> [CUSTOMER=alice] [MESSAGE=\"...\"]"
  echo "examples: $(cd examples && for f in */agent.yaml; do printf '%s ' "${f%/agent.yaml}"; done)"
  exit 1
fi
case "$name" in
  order-status) default="Where are my orders?" ;;
  account-info) default="What is my email?" ;;
  refund-desk) default="Please refund A-1001" ;;
  *) default="Hello" ;;
esac
customer=${CUSTOMER:-alice}
message=${MESSAGE:-$default}
# The shop has three customers (tools/server.py). Stopping here on any other name, before anything is deployed
case "$customer" in
  alice | bob | carol) ;;
  *) echo "CUSTOMER must be alice, bob or carol, in lower case. Got: $customer"; exit 1 ;;
esac

# Applying the allowlist too, so this works on a cluster that was up before the example was added
kubectl apply -f deploy/40-tool-policy.yaml -f "examples/$name/agent.yaml" >/dev/null
# The Agent can report Ready for the previous version of its pod, so waiting on the rollout as well
kubectl wait "agent/$name" -n kagent --for=condition=Ready --timeout=300s >/dev/null
kubectl rollout status "deploy/$name" -n kagent --timeout=300s >/dev/null
echo "ASK   $name, as $customer: $message"
scripts/ask-agent.sh "$name" "$customer" "$message"
