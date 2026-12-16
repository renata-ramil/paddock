#!/usr/bin/env bash
# Choosing the model for the example agents. With nothing set, it is the mock LLM and needs no key.
#   MODEL_URL   base URL of an OpenAI-compatible API, such as https://api.openai.com/v1
#   MODEL_NAME  model name at that URL, required with MODEL_URL
#   MODEL_KEY   API key for that URL, optional. It goes to Secret kagent/examples-model-key and is never printed.
# Each run sets all three, so a key is never kept for another URL.
set -euo pipefail
cd "$(dirname "$0")/.."
MANIFEST=agents/examples-model-config.yaml
url=${MODEL_URL:-}
name=${MODEL_NAME:-}
key=${MODEL_KEY:-}

if [ -z "$url" ]; then
  [ -z "$name$key" ] || { echo "MODEL_NAME and MODEL_KEY need MODEL_URL"; exit 1; }
  patch='{}'
else
  # Agent pods may only reach public addresses on 443 (deploy/50-netpol.yaml), so any other URL would time out
  [[ "$url" =~ ^https://[A-Za-z0-9.-]+(:443)?(/[A-Za-z0-9._~/-]*)?$ ]] ||
    { echo "MODEL_URL must be a public https URL on port 443, with no query string"; exit 1; }
  [[ "$name" =~ ^[A-Za-z0-9._:/@-]+$ ]] || { echo "MODEL_NAME is missing or has unexpected characters"; exit 1; }
  patch="{\"spec\":{\"model\":\"$name\",\"openAI\":{\"baseUrl\":\"$url\"}}}"
fi

# The key travels on stdin, so it does not show up in the process list
store_key() {
  printf '%s' "$1" |
    kubectl create secret generic examples-model-key -n kagent --dry-run=client -o yaml --from-file=OPENAI_API_KEY=/dev/stdin |
    kubectl apply --server-side --force-conflicts -f - >/dev/null
}

# Clearing the old key before the URL changes, so it is never sent to the new one
store_key not-set
kubectl patch --local -f "$MANIFEST" --type merge -p "$patch" -o yaml | kubectl apply -f - >/dev/null
[ -z "$key" ] || store_key "$key"
kubectl get modelconfig examples-model-config -n kagent -o jsonpath='example agents use {.spec.model} at {.spec.openAI.baseUrl}{"\n"}'
