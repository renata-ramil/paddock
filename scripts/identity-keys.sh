#!/usr/bin/env bash
# Creating the two ES256 signing keys for customer identity. Private keys are never printed or written to disk.
#   paddock/paddock-customer-login  stands in for the shop's login. Only scripts run by a cluster admin read it.
#   paddock/paddock-sts-key         signs exchanged tokens. Only the token exchange mounts it.
# The public halves go to ConfigMap paddock-token-keys, which the token exchange and the tool server mount.
set -euo pipefail
for s in paddock-customer-login paddock-sts-key; do
  kubectl get secret "$s" -n paddock >/dev/null 2>&1 && continue
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 2>/dev/null |
    kubectl create secret generic "$s" -n paddock --from-file=key.pem=/dev/stdin >/dev/null
  echo "created paddock/$s"
done
public() { kubectl get secret "$1" -n paddock -o jsonpath='{.data.key\.pem}' | base64 -d | openssl pkey -pubout; }
kubectl create configmap paddock-token-keys -n paddock --dry-run=client -o yaml \
  --from-literal=customer-login.pub="$(public paddock-customer-login)" \
  --from-literal=sts.pub="$(public paddock-sts-key)" | kubectl apply -f - >/dev/null
