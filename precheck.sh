#!/bin/bash
# Same as "make precheck", which provides the values of project.env. Read-only: nothing is changed.
# Fails if something prevents the installation; a warning or a skipped check does not count as a failure.
. "$(dirname "$0")/lib.sh"

check_tools() {
	local tool absent=0
	section Tools
	for tool in kubectl flux jq; do
		if command -v "$tool" >/dev/null; then
			ok "$tool is installed"
		else
			fail "$tool is missing"
			absent=1
		fi
	done
	return $absent
}

check_values() {
	local out m unknown=
	section project.env
	if [[ $IDIG_NAMESPACE =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; then
		ok "IDIG_NAMESPACE is a valid name"
	else
		fail "IDIG_NAMESPACE is not a valid name: $IDIG_NAMESPACE" "Lowercase letters, digits and dashes, such as idig-lite"
	fi
	if [[ $TLS_ISSUER_KIND =~ ^(ClusterIssuer|Issuer)$ ]]; then
		ok "TLS_ISSUER_KIND is valid"
	else
		fail "TLS_ISSUER_KIND is not valid: $TLS_ISSUER_KIND" "ClusterIssuer or Issuer"
	fi
	if [[ $ADAPTER_REPLICAS =~ ^[1-9][0-9]*$ && $ADAPTER_CPU =~ ^[1-9][0-9]*$ ]]; then
		ok "ADAPTER_REPLICAS and ADAPTER_CPU are whole numbers"
	else
		fail "ADAPTER_REPLICAS and ADAPTER_CPU must be whole numbers, 1 or more: $ADAPTER_REPLICAS, $ADAPTER_CPU"
	fi
	for m in ${MODELS//,/ }; do
		[ -f "models/$m.yaml" ] || unknown+=" $m"
	done
	if [ -z "$unknown" ]; then
		ok "MODELS are profiles of models/"
	else
		fail "MODELS: not in models/:$unknown" "One of: $(cd models && ls | sed 's/.yaml//' | xargs)"
	fi
	if out=$(bash -o pipefail -c "$RENDER" 2>&1 >/dev/null); then
		ok "The manifests can be rendered"
	else
		fail "The manifests cannot be rendered: $(tail -n1 <<<"$out")" "make build"
	fi
}

# The cluster has the image, or can pull it from a registry
check_image() {
	local name=$ADAPTER_IMAGE first=${ADAPTER_IMAGE%%/*} registry=true built
	section Image
	built=$(docker image inspect "$ADAPTER_IMAGE" --format '{{index .Config.Labels "io.idig.guardrail-adapter.models"}}' 2>/dev/null)
	if [ -n "$built" ] && [ "$built" != "$MODELS" ]; then
		fail "The image $ADAPTER_IMAGE holds the models $built, not $MODELS" "Change its tag in project.env, then make image"
	fi
	# The full name, as the nodes report it
	if [[ $name != */* ]]; then
		name=docker.io/library/$name registry=false
	elif [[ $first != *[.:]* && $first != localhost ]]; then
		name=docker.io/$name
	fi
	if k get nodes -o json 2>/dev/null | jq -e --arg name "$name" 'any(.items[].status.images[]?.names[]?; . == $name)' >/dev/null; then
		ok "The cluster has the image $ADAPTER_IMAGE"
	elif [ "$registry" = false ]; then
		fail "The cluster does not have the image $ADAPTER_IMAGE" "make image, then make import for k3s on this machine; or name it after a registry, then make push"
	elif command -v docker >/dev/null && docker manifest inspect "$ADAPTER_IMAGE" >/dev/null 2>&1; then
		ok "The registry has the image $ADAPTER_IMAGE"
	else
		warn "The image $ADAPTER_IMAGE was found neither in the cluster nor in the registry" "make image, then make push; or docker login, if the registry needs it"
	fi
}

check_needs() {
	local out
	section "Needs of the adapter"
	if ! k get --raw /apis/cert-manager.io/v1 >/dev/null 2>&1; then
		fail "cert-manager is not installed" "It issues the certificate of the service"
		return
	fi
	ok "cert-manager is installed"
	out=$(condition "${TLS_ISSUER_KIND,,}.cert-manager.io/$TLS_ISSUER_NAME" Ready -n "$IDIG_NAMESPACE")
	if [[ $out == True* ]]; then
		ok "The $TLS_ISSUER_KIND $TLS_ISSUER_NAME is ready"
	else
		fail "The $TLS_ISSUER_KIND $TLS_ISSUER_NAME is not ready: ${out#False }" "kubectl get clusterissuer,issuer -A, then fix TLS_ISSUER_NAME"
	fi
}

check_namespace() {
	local phase out
	section "Namespace $IDIG_NAMESPACE"
	phase=$(k get namespace "$IDIG_NAMESPACE" --ignore-not-found -o jsonpath='{.status.phase}' 2>/dev/null)
	case $phase in
	'') ok "It will be created" ;;
	Terminating) fail "It is being deleted" "Wait until it is gone" ;;
	*)
		# Finds the changes that Kubernetes refuses
		if out=$(bash -o pipefail -c "$RENDER | $APPLY --dry-run=server -f -" 2>&1 >/dev/null); then
			ok "The cluster accepts the manifests"
		else
			fail "The cluster refuses the manifests: $(grep -v '^Warning' <<<"$out" | head -n1)" "Compare project.env with what is installed"
		fi
		;;
	esac
}

if ! check_tools; then
	section "project.env, cluster"
	skip "They cannot be checked without these tools"
	summary READY "NOT READY"
fi
check_values
if check_cluster; then
	check_image
	check_needs
	check_namespace
fi
summary READY "NOT READY"
