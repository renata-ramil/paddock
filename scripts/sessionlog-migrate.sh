#!/usr/bin/env bash
# Applying the refund ledger schema and the tool server login to the session log database. Safe to rerun.
# The password travels over stdin from the Secret to psql; it is never printed or written to disk.
set -euo pipefail
{
  echo "SET client_min_messages = warning;"
  kubectl get configmap sessionlog-init -n paddock -o jsonpath='{.data.02-refunds\.sql}'
  printf "ALTER ROLE paddock_tools PASSWORD '%s';\n" \
    "$(kubectl get secret paddock-sessionlog-db -n paddock -o jsonpath='{.data.tools-password}' | base64 -d)"
} | kubectl exec -i -n paddock sessionlog-db-0 -- psql -q -v ON_ERROR_STOP=1 -U postgres -d sessionlog
echo "session log schema applied"
