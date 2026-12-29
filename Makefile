# infra-idig-guardrail-adapter: make image, make deploy, then make postcheck. Cluster values come from project.env.

SHELL       := /bin/bash
.SHELLFLAGS := -eo pipefail -c
.ONESHELL:
.SILENT:
.DEFAULT_GOAL := help

# Every value of project.env is a make variable, also exported to the commands
-include project.env
export

VARS   := IDIG_NAMESPACE MODELS ADAPTER_IMAGE ADAPTER_REPLICAS ADAPTER_CPU ADAPTER_MEMORY TLS_ISSUER_KIND TLS_ISSUER_NAME
RENDER := kubectl kustomize k8s | flux envsubst --strict
APPLY  := kubectl apply --server-side --force-conflicts

help: ## Show this help
	grep -E '^[a-z-]+:.*## ' Makefile | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

# Fails before anything is changed if a value is missing
env:
	test -f project.env || { echo "project.env is missing: cp project.env.example project.env"; exit 1; }
	for v in $(VARS); do [ -n "$${!v}" ] || { echo "$$v is not set in project.env"; exit 1; }; done

image: env ## Build the image, with the models MODELS inside
	for m in $${MODELS//,/ }; do
		[ -f "models/$$m.yaml" ] || { echo "MODELS: $$m is not one of: $$(cd models && ls | sed "s/.yaml//" | xargs)"; exit 1; }
	done
	docker build --provenance=false --build-arg MODELS="$$MODELS" -t "$$ADAPTER_IMAGE" .

test: env ## Run the tests of the code in the image
	docker run --rm --network none -v "$$PWD/tests:/tests:ro" --entrypoint python "$$ADAPTER_IMAGE" -B -m unittest discover -s /tests

import: env ## Copy the image to k3s on this machine, without a registry (sudo)
	docker save "$$ADAPTER_IMAGE" | sudo k3s ctr images import -
	echo "Waiting until the node reports the image, for make precheck"
	for _ in {1..60}; do
		if kubectl get nodes -o json | grep -qF "$$ADAPTER_IMAGE\""; then exit 0; fi
		sleep 5
	done
	echo "The node does not report it: is kubectl on this machine's cluster?"
	exit 1

push: env ## Push the image to its registry
	docker push "$$ADAPTER_IMAGE"

precheck: env ## Check that everything is ready for make deploy
	./precheck.sh

deploy: precheck ## Deploy the adapter
	kubectl create namespace $$IDIG_NAMESPACE --dry-run=client -o yaml | $(APPLY) -f -
	$(RENDER) | $(APPLY) -f -
	kubectl -n $$IDIG_NAMESPACE rollout status deployment/idig-guardrail-adapter --timeout=600s

postcheck: env ## Check the adapter, with requests to classify
	./postcheck.sh

build: env ## Print the manifests rendered with this cluster's values
	$(RENDER)

destroy: env ## Delete the adapter, keep the namespace (CONFIRM=yes)
	[ "$(CONFIRM)" = yes ] || { echo "The proxies that ask the adapter will answer 502: make destroy CONFIRM=yes"; exit 1; }
	$(RENDER) | kubectl delete --ignore-not-found -f -
	kubectl -n $$IDIG_NAMESPACE delete configmap -l app.kubernetes.io/name=idig-guardrail-adapter --ignore-not-found
	kubectl -n $$IDIG_NAMESPACE delete secret idig-guardrail-adapter-tls --ignore-not-found

.PHONY: help env image test import push precheck deploy postcheck build destroy
