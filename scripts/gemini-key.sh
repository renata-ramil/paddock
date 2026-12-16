#!/usr/bin/env bash
# Adding GOOGLE_API_KEY to a cluster that `make up` first built without one. A key that is already there is left alone.
# Only support-agent and kagent's own agents use it. The key is never printed.
set -euo pipefail
current=$(kubectl get secret kagent-gemini -n kagent -o jsonpath='{.data.GOOGLE_API_KEY}' | base64 -d)
[ "$current" = not-set ] || exit 0
if [ -z "${GOOGLE_API_KEY:-}" ]; then
  echo "no GOOGLE_API_KEY: support-agent starts but cannot answer, and make eval needs a key"
  exit 0
fi
printf '{"data":{"GOOGLE_API_KEY":"%s"}}' "$(printf '%s' "$GOOGLE_API_KEY" | base64 | tr -d '\n')" |
  kubectl patch secret kagent-gemini -n kagent --type merge --patch-file /dev/stdin >/dev/null
echo "added GOOGLE_API_KEY to kagent/kagent-gemini"
