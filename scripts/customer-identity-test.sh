#!/usr/bin/env bash
# Proving an agent cannot act for a customer without that customer's signed token.
# Runs scripts/customer_identity_probe.py as paddock-harness with direct access to its own SVIDs, like a
# compromised agent that ignores the sidecar. The good and bad tokens it tries come from evals/customer_tokens.py.
set -euo pipefail
PY=(uv run --quiet --no-project --with pyjwt==2.15.1 --with cryptography==51.0.1 python evals/customer_tokens.py)
NAME=customer-identity-test
cleanup() {
  kubectl delete job/$NAME secret/$NAME configmap/$NAME -n kagent --ignore-not-found --wait=false >/dev/null
}
trap cleanup EXIT
kubectl delete job $NAME -n kagent --ignore-not-found >/dev/null

# Passing tokens through pipes into a Secret, so none is printed or written to disk
HARNESS=spiffe://paddock.local/ns/kagent/sa/paddock-harness
kubectl create secret generic $NAME -n kagent --dry-run=client -o yaml \
  --from-file=alice=<("${PY[@]}" alice) \
  --from-file=forged=<("${PY[@]}" bob --forged) \
  --from-file=expired=<("${PY[@]}" bob --expired) \
  --from-file=forged-exchanged=<("${PY[@]}" bob --forged --exchanged $HARNESS) \
  --from-file=other-agent=<("${PY[@]}" alice --exchanged spiffe://paddock.local/ns/kagent/sa/support-agent) |
  kubectl apply -f - >/dev/null
kubectl create configmap $NAME -n kagent --dry-run=client -o yaml \
  --from-file=probe.py=scripts/customer_identity_probe.py --from-file=evals/mcp_client.py | kubectl apply -f - >/dev/null

uv run --quiet --no-project --with pyyaml==6.0.3 python - <<'PY' | kubectl apply -f - >/dev/null
import yaml
docs = list(yaml.safe_load_all(open("deploy/70-harness-demo.yaml")))
print(yaml.safe_dump(next(d for d in docs if d["kind"] == "ServiceAccount")) + "---")
job = next(d for d in docs if d["kind"] == "Job")
name = job["metadata"]["name"] = "customer-identity-test"
job["spec"]["backoffLimit"] = 0
spec = job["spec"]["template"]["spec"]
spec["serviceAccountName"] = "paddock-harness"
# Using the proxy image, which has the SPIFFE client, and waiting on the sidecar so SPIRE has registered the pod
c = spec["containers"][0]
c.update(name="probe", env=[{"name": "PYTHONWARNINGS", "value": "ignore"}], command=["python", "/probe/probe.py"])
c["image"] = spec["initContainers"][0]["image"]
c["volumeMounts"] = [
    {"name": "spiffe-workload-api", "mountPath": "/spiffe-workload-api", "readOnly": True},
    {"name": "probe", "mountPath": "/probe"},
    {"name": "tokens", "mountPath": "/tokens"},
]
spec["volumes"] += [{"name": "probe", "configMap": {"name": name}}, {"name": "tokens", "secret": {"secretName": name}}]
print(yaml.safe_dump(job))
PY
# Waiting for either end state, so a failed probe shows its output right away
for _ in $(seq 1 90); do
  done=$(kubectl get job $NAME -n kagent -o jsonpath='{.status.succeeded}{.status.failed}')
  [ -n "$done" ] && break
  sleep 2
done
out=$(kubectl logs -n kagent job/$NAME -c probe)
echo "$out"
if [ "$(echo "$out" | grep -c '^PASS')" = 12 ] && ! echo "$out" | grep -q '^FAIL'; then
  echo "PASS: no customer without their signed token, and no token works for another agent"
else
  echo "FAIL"; exit 1
fi
