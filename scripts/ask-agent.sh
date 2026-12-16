#!/usr/bin/env bash
# Sending one message to an agent as a signed-in customer, and printing its tool calls and its reply.
#   scripts/ask-agent.sh order-status alice "Where are my orders?"
# The customers are alice, bob and carol. Uses the current kubectl context.
set -euo pipefail
[ $# = 3 ] || { echo "usage: $0 AGENT CUSTOMER MESSAGE"; exit 1; }
cd "$(dirname "$0")/.."
log=$(mktemp)
kubectl port-forward -n kagent "svc/$1" :8080 >"$log" 2>&1 &
pf=$!
disown
trap 'kill $pf 2>/dev/null || true; rm -f "$log"' EXIT
# kubectl picks a free local port and prints it
port=
for _ in $(seq 1 20); do
  port=$(sed -n 's/^Forwarding from 127.0.0.1:\([0-9]*\).*/\1/p' "$log")
  [ -z "$port" ] && kill -0 $pf 2>/dev/null || break
  sleep 0.5
done
[ -n "$port" ] || { echo "cannot reach $1:"; cat "$log"; exit 1; }

PYTHONPATH=evals uv run --quiet --no-project --with httpx==0.28.1 --with pyyaml==6.0.3 --with pyjwt==2.15.1 --with cryptography==51.0.1 \
  python - "http://127.0.0.1:$port/" "$2" "$3" <<'PY'
import json
import sys

from run_evals import a2a_send, parse_task

url, customer, message = sys.argv[1:]
reply, calls, state = parse_task(a2a_send(url, customer, message, timeout=120))
for c in calls:
    print("TOOL ", c["name"], json.dumps(c.get("args") or {}))
print("REPLY", reply)
if state != "completed":
    sys.exit(f"the task ended as {state}")
PY
