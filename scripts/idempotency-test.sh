#!/usr/bin/env bash
# Proving refund_order is idempotent. Runs a Job as paddock-harness, the identity allowed to refund.
# Same key twice (a retry after a crash) must refund once and return the first result.
# A different key must refund again. Reusing a key for another order must fail.
# The refund ledger in Postgres is checked as the source of truth, along with the logins' privileges
# and the guard that rejects UPDATE and DELETE on it.
set -euo pipefail
RUN="idem-$(date +%s)"
PSQL=(kubectl exec -n paddock sessionlog-db-0 -- psql -U postgres -d sessionlog -tA)

kubectl delete job idempotency-test -n kagent --ignore-not-found >/dev/null
RUN="$RUN" python3 - <<'PY' | kubectl apply -f - >/dev/null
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
c["env"] = [{"name": "RUN", "value": os.environ["RUN"]}]
c["command"] = ["python", "-c", (
    "import json, os\n"
    "from mcp_client import MCPSession\n"
    "s = MCPSession('http://127.0.0.1:15001/mcp', {'X-Caller': 'alice'})\n"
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
if echo "$out" | grep -q "SAME_KEY_SAME_RESULT True" && echo "$out" | grep -q "NEW_KEY_NEW_REFUND True" \
  && echo "$out" | grep -q "KEY_REUSE_REJECTED True" && [ "$r" = "1|1" ] && [ "$p" = "f|f" ] && [ "$g" = "2" ]; then
  echo "PASS: same key refunds once, a different key refunds again, and the ledger cannot be changed"
else
  echo "FAIL"; exit 1
fi
