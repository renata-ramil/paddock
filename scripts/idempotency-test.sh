#!/usr/bin/env bash
# Proving refund_order is idempotent. Runs a Job as paddock-harness, the identity allowed to refund.
# Same key twice (a retry after a crash) must refund once and return the first result.
# A different key must refund again. Reusing a key for another order must fail.
# The refund ledger in Postgres is checked as the source of truth, along with the logins' privileges
# and the guard that rejects UPDATE and DELETE on it.
# delete_account takes a key too. No identity is allowed to call it through the gateway, and the test keeps it
# that way: it checks the gateway still denies paddock-harness, then calls the tool from inside the tool server pod.
set -euo pipefail
RUN="idem-$(date +%s)"
PSQL=(kubectl exec -n paddock sessionlog-db-0 -- psql -U postgres -d sessionlog -tA)

TOKENS=(uv run --quiet --no-project --with pyjwt==2.15.1 --with cryptography==51.0.1 python evals/customer_tokens.py)

kubectl delete job idempotency-test -n kagent --ignore-not-found >/dev/null
"${TOKENS[@]}" alice |
  kubectl create secret generic idempotency-test -n kagent --from-file=token=/dev/stdin --dry-run=client -o yaml | kubectl apply -f - >/dev/null
trap 'kubectl delete secret idempotency-test -n kagent --ignore-not-found >/dev/null' EXIT
RUN="$RUN" uv run --quiet --no-project --with pyyaml==6.0.3 python - <<'PY' | kubectl apply -f - >/dev/null
import os
import yaml
docs = list(yaml.safe_load_all(open("deploy/70-harness-demo.yaml")))
job = next(d for d in docs if d["kind"] == "Job")
job["metadata"]["name"] = "idempotency-test"
spec = job["spec"]["template"]["spec"]
spec["serviceAccountName"] = "paddock-harness"
job["spec"]["backoffLimit"] = 0
c = spec["containers"][0]
c["name"] = "probe"
c["env"] = [
    {"name": "RUN", "value": os.environ["RUN"]},
    {"name": "CUSTOMER_TOKEN", "valueFrom": {"secretKeyRef": {"name": "idempotency-test", "key": "token"}}},
]
c["command"] = ["python", "-c", (
    "import json, os\n"
    "from mcp_client import MCPSession\n"
    "s = MCPSession('http://127.0.0.1:15001/mcp', {'X-Customer-Token': os.environ['CUSTOMER_TOKEN']})\n"
    "run = os.environ['RUN']\n"
    "def refund(order, key):\n"
    "    r = s.call_tool('refund_order', {'order_id': order, 'idempotency_key': key})['result']\n"
    "    text = r['content'][0]['text']\n"
    "    return ('error', text) if r.get('isError') else json.loads(text)['refund_id']\n"
    "first = refund('A-1001', run + ':k1')\n"
    "retry = refund('A-1001', run + ':k1')\n"
    "other = refund('A-1001', run + ':k2')\n"
    "reuse = refund('A-1002', run + ':k1')\n"
    "print('FIRST', first, 'RETRY', retry, 'OTHER', other)\n"
    "print('SAME_KEY_SAME_RESULT', first == retry)\n"
    "print('NEW_KEY_NEW_REFUND', other != first)\n"
    "print('KEY_REUSE_REJECTED', reuse[0] == 'error')\n"
    "d = s.call_tool('delete_account', {'idempotency_key': run + ':d1'})\n"
    "print('DELETE_DENIED_AT_GATEWAY', d.get('http_status') == 400 and 'result' not in d)\n"
)]
print(yaml.safe_dump(job))
PY
kubectl wait job/idempotency-test -n kagent --for=condition=complete --timeout=180s >/dev/null
out=$(kubectl logs -n kagent job/idempotency-test -c probe)
echo "$out"
kubectl delete job idempotency-test -n kagent --wait=false >/dev/null

r=$("${PSQL[@]}" -c "select count(*) filter (where idempotency_key = '$RUN:k1'), count(*) filter (where idempotency_key = '$RUN:k2') from refunds where caller = 'alice'")
echo "ledger rows for key k1 | key k2 = $r"
# Checking least privilege: the tool server login sees only the ledger, and harnesses cannot touch it
p=$("${PSQL[@]}" -c "select has_table_privilege('paddock_tools', 'session_events', 'select'), has_table_privilege('sessionlog', 'refunds', 'select')")
echo "tools can read session_events | harness can read refunds = $p"
# Checking the ledger is append-only, even for the superuser; the rollback keeps the rows if the guard were missing
a=$("${PSQL[@]}" -c "begin; update refunds set order_id = order_id where idempotency_key = '$RUN:k1'; rollback;" 2>&1 || true)
d=$("${PSQL[@]}" -c "begin; delete from refunds where idempotency_key = '$RUN:k1'; rollback;" 2>&1 || true)
g=$(echo "$a$d" | grep -c "refunds is append-only" || true)
echo "update and delete rejected by the append-only guard = $g of 2"

# Calling delete_account on the pod's own loopback, the only path to it that needs no allow rule at the gateway
# The call carries an exchanged token made here with the cluster's key, sent over stdin so it is not on a command line.
AGENT=spiffe://paddock.local/ns/kagent/sa/paddock-harness
del=$({ printf 'AGENT, TOKEN = "%s", "%s"\n' "$AGENT" "$("${TOKENS[@]}" alice --exchanged "$AGENT")"; cat <<'PY'
import json
import os
import urllib.request

run = os.environ["RUN"]


def delete(key):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "delete_account", "arguments": {"idempotency_key": key}}}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "X-Customer-Token": TOKEN, "X-Agent-Spiffe-Id": AGENT}
    req = urllib.request.Request("http://127.0.0.1:8000/mcp", json.dumps(body).encode(), headers)
    r = json.load(urllib.request.urlopen(req, timeout=30))["result"]
    text = r["content"][0]["text"]
    return ("error", text) if r.get("isError") else json.loads(text)["deletion_id"]


first, retry, other, empty = delete(run + ":d1"), delete(run + ":d1"), delete(run + ":d2"), delete("")
print("DELETE FIRST", first, "RETRY", retry, "OTHER", other)
print("DELETE_SAME_KEY_SAME_RESULT", first == retry)
print("DELETE_NEW_KEY_NEW_REQUEST", other != first)
print("DELETE_EMPTY_KEY_REJECTED", empty[0] == "error")
PY
} | kubectl exec -i -n paddock deploy/paddock-tools -- env RUN="$RUN" python -)
echo "$del"
dr=$("${PSQL[@]}" -c "select count(*) filter (where idempotency_key = '$RUN:d1'), count(*) filter (where idempotency_key = '$RUN:d2') from account_deletions where caller = 'alice'")
echo "deletion ledger rows for key d1 | key d2 = $dr"
dg=$("${PSQL[@]}" -c "begin; delete from account_deletions where idempotency_key = '$RUN:d1'; rollback;" 2>&1 | grep -c "account_deletions is append-only" || true)
echo "delete on the deletion ledger rejected by the append-only guard = $dg of 1"
if ! { echo "$out" | grep -q "DELETE_DENIED_AT_GATEWAY True" && echo "$del" | grep -q "DELETE_SAME_KEY_SAME_RESULT True" \
  && echo "$del" | grep -q "DELETE_NEW_KEY_NEW_REQUEST True" && echo "$del" | grep -q "DELETE_EMPTY_KEY_REJECTED True" \
  && [ "$dr" = "1|1" ] && [ "$dg" = "1" ]; }; then
  echo "FAIL: delete_account"; exit 1
fi
if echo "$out" | grep -q "SAME_KEY_SAME_RESULT True" && echo "$out" | grep -q "NEW_KEY_NEW_REFUND True" \
  && echo "$out" | grep -q "KEY_REUSE_REJECTED True" && [ "$r" = "1|1" ] && [ "$p" = "f|f" ] && [ "$g" = "2" ]; then
  echo "PASS: same key refunds once, a different key refunds again, and the ledger cannot be changed"
  echo "PASS: delete_account is denied at the gateway and runs once per key at the tool"
else
  echo "FAIL"; exit 1
fi
