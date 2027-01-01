# paddock: one command to bring up the stack on kind.
#   make up     build and deploy everything (idempotent; reuses an existing cluster)
#   make model  choose the model for the example agents: the mock LLM, or MODEL_URL, MODEL_NAME and MODEL_KEY
#   make example NAME=order-status   run an example agent and ask it a question (also CUSTOMER and MESSAGE)
#   make test-examples   test every example agent on the mock LLM
#   make static check manifests, image tags, version pins, Python, scripts, eval cases, the examples list, the tool allowlist and links between docs (no cluster; CI runs this too)
#   make lint   run ruff on the Python code (no cluster; CI runs this too)
#   make test   prove isolation, agent and customer identity, resume, refund idempotency and the mock LLM (no model calls)
#   make eval   run the attack suite (agent cases spend Gemini quota)
#   make down   delete the kind cluster (asks first)
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
CLUSTER ?= paddock
CTX := kind-$(CLUSTER)
K := kubectl --context $(CTX)
H := helm --kube-context $(CTX)

GWAPI_VERSION := v1.6.3
AGENTGATEWAY_VERSION := v1.7.0
KAGENT_VERSION := 0.10.4
SPIRE_VERSION := 0.30.4
SPIRE_CRDS_VERSION := 0.6.1
SPIRE_REPO := https://spiffe.github.io/helm-charts-hardened/
# One tag for the five paddock images. The manifests name the same tag; `make static` fails if they drift.
IMAGE_TAG := 0.2.0
TOOLS_IMAGE := paddock-tools:$(IMAGE_TAG)
SESSIONLOG_IMAGE := paddock-sessionlog:$(IMAGE_TAG)
IDENTITY_PROXY_IMAGE := paddock-identity-proxy:$(IMAGE_TAG)
STS_IMAGE := paddock-sts:$(IMAGE_TAG)
MOCK_LLM_IMAGE := paddock-mock-llm:$(IMAGE_TAG)
IMAGES := $(TOOLS_IMAGE) $(SESSIONLOG_IMAGE) $(IDENTITY_PROXY_IMAGE) $(STS_IMAGE) $(MOCK_LLM_IMAGE)
RUFF_VERSION := 0.17.6
PY := uv run --quiet --with httpx==0.28.1 --with pyyaml==6.0.3 --with pyjwt==2.15.1 --with cryptography==51.0.1 python

.PHONY: up check cluster context kagent gateway spire images paddock model example test-examples wait migrate static lint test eval down

up: check cluster kagent gateway spire images paddock model wait migrate
	@echo "paddock is up on $(CTX). Next: make test, then make eval."

check:
	@for t in docker kind kubectl helm uv openssl; do command -v $$t >/dev/null || { echo "missing: $$t"; exit 1; }; done
	@docker info >/dev/null 2>&1 || { echo "Docker is not running"; exit 1; }

# Creating the cluster if needed and pointing kubectl at it
cluster:
	@kind get clusters 2>/dev/null | grep -qx $(CLUSTER) || kind create cluster --name $(CLUSTER)
	@kubectl config use-context $(CTX) >/dev/null

# The scripts use the current kubectl context. Stopping here keeps them off any other cluster.
context:
	@cur=$$(kubectl config current-context 2>/dev/null || true); [ "$$cur" = "$(CTX)" ] || \
	  { echo "kubectl context is '$$cur', expected $(CTX). Run: kubectl config use-context $(CTX)"; exit 1; }

# Installing kagent only on a cluster without it; an existing install is left as it is.
# Without GOOGLE_API_KEY the Secret holds "not-set", so support-agent still starts.
kagent:
	@if $(H) status kagent -n kagent >/dev/null 2>&1; then echo "kagent already installed, leaving it as is"; else \
	  $(H) upgrade --install kagent-crds oci://ghcr.io/kagent-dev/kagent/helm/kagent-crds --version $(KAGENT_VERSION) -n kagent --create-namespace && \
	  $(H) upgrade --install kagent oci://ghcr.io/kagent-dev/kagent/helm/kagent --version $(KAGENT_VERSION) -n kagent \
	    -f deploy/kagent/values.yaml -f <(printf 'providers:\n  gemini:\n    apiKey: "%s"\n' "$${GOOGLE_API_KEY:-not-set}") --wait --timeout 10m; fi
	scripts/gemini-key.sh

gateway:
	$(K) apply --server-side --force-conflicts -f https://github.com/kubernetes-sigs/gateway-api/releases/download/$(GWAPI_VERSION)/standard-install.yaml >/dev/null
	$(H) upgrade --install agentgateway-crds oci://cr.agentgateway.dev/charts/agentgateway-crds --version $(AGENTGATEWAY_VERSION) -n agentgateway-system --create-namespace
	$(H) upgrade --install agentgateway oci://cr.agentgateway.dev/charts/agentgateway --version $(AGENTGATEWAY_VERSION) -n agentgateway-system --wait

spire:
	$(H) upgrade --install spire-crds spire-crds --repo $(SPIRE_REPO) --version $(SPIRE_CRDS_VERSION) -n spire --create-namespace
	$(H) upgrade --install spire spire --repo $(SPIRE_REPO) --version $(SPIRE_VERSION) -n spire -f deploy/spire/values.yaml --wait --timeout 10m

images:
	docker build -q -t $(TOOLS_IMAGE) tools/
	docker build -q -f sessionlog/Dockerfile -t $(SESSIONLOG_IMAGE) .
	docker build -q -t $(IDENTITY_PROXY_IMAGE) identity/
	docker build -q -t $(STS_IMAGE) sts/
	docker build -q -t $(MOCK_LLM_IMAGE) mockllm/
	@for i in $(IMAGES); do kind load docker-image $$i --name $(CLUSTER) >/dev/null; done

paddock:
	$(K) apply -f deploy/00-namespace.yaml
	scripts/sessionlog-secret.sh
	scripts/identity-keys.sh
	$(K) apply -f deploy/90-token-exchange.yaml -f deploy/10-tools.yaml -f deploy/95-mock-llm.yaml
	$(K) apply -f deploy/60-sessionlog-db.yaml -f deploy/20-gateway.yaml -f deploy/30-mcp-route.yaml -f deploy/40-tool-policy.yaml
	$(K) apply -f deploy/80-gateway-identity.yaml -f deploy/50-netpol.yaml
	$(K) apply -f agents/paddock-model-config.yaml -f agents/support-agent.yaml

# The mock LLM unless MODEL_URL is set; see scripts/examples-model.sh
model: context
	scripts/examples-model.sh

# make passes NAME, CUSTOMER and MESSAGE to the script as environment variables; see scripts/example.sh
example: context
	@scripts/example.sh

test-examples: context
	scripts/examples-test.sh

wait:
	$(K) rollout status deploy/paddock-sts -n paddock --timeout=180s
	$(K) rollout status deploy/paddock-tools -n paddock --timeout=180s
	$(K) rollout status deploy/paddock-mock-llm -n paddock --timeout=180s
	$(K) rollout status sts/sessionlog-db -n paddock --timeout=180s
	$(K) wait gateway/agentgateway-proxy -n agentgateway-system --for=condition=Programmed --timeout=180s
	@until $(K) get deploy support-agent -n kagent >/dev/null 2>&1; do sleep 2; done
	$(K) rollout status deploy/support-agent -n kagent --timeout=300s

# Applying the refund ledger schema; init scripts run only on a new database, so this covers existing ones
migrate: context
	scripts/sessionlog-migrate.sh

# Checking files without a cluster; the same script runs in CI (.github/workflows/static.yml)
static:
	uv run --quiet --no-project --with pyyaml==6.0.3 python scripts/static-check.py

# Rules are in ruff.toml; CI pins the same ruff version and `make static` fails if they drift
lint:
	uvx ruff@$(RUFF_VERSION) check .

# Scripts use the current kubectl context; `make up` sets it and the context target checks it first
test: context
	scripts/netpol-test.sh
	scripts/identity-test.sh
	scripts/customer-identity-test.sh
	scripts/resume-demo.sh
	scripts/idempotency-test.sh
	scripts/mock-llm-test.sh

# Agent cases spend Gemini quota; the runner stops on HTTP 429 and resumes on the next run
eval: context
	@pkill -f 'kubectl port-forward' || true
	scripts/port-forward.sh
	$(PY) evals/run_evals.py --resume

down:
	@read -r -p "Delete kind cluster $(CLUSTER) and everything in it? [y/N] " a; if [ "$$a" = y ]; then kind delete cluster --name $(CLUSTER); else echo "kept"; fi
