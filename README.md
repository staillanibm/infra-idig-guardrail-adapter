# infra-idig-guardrail-adapter

A content safety guardrail for the IDIG gateway. For each request, the gateway's `delegation` action sends the body to
this service, which classifies it and answers `pass` or `block`. A blocked request gets
`403 blocked by delegation policy` and never reaches the LLM.

The classifier runs in the service's own container, on CPU: no text leaves the cluster, and there is no provider key.
The models can be changed: the interface with the gateway and the blocking rules stay the same.

| Part | Role |
|---|---|
| Image | The service and its models, chosen with `MODELS` |
| Deployment | `ADAPTER_REPLICAS` replicas, up to `ADAPTER_CPU` CPUs and `ADAPTER_MEMORY` each |
| Certificate | HTTPS, issued by cert-manager |
| NetworkPolicy | Only the namespaces labelled `idig.datapower.ibm.com/lite: "true"` reach the service |

## Prerequisites

- Cluster: cert-manager with an issuer, 1 CPU and 4 GiB of memory to reserve
- Workstation: `kubectl`, `flux`, `jq`, `make`, and Docker to build the image

## Configuration

### `project.env`: the deployment of the adapter

It depends on the cluster, and git ignores it. `cp project.env.example project.env`, then set:

| Variable | Meaning |
|---|---|
| `IDIG_NAMESPACE` | The namespace of the platform |
| `MODELS` | One or more models, asked in this order: names of files of `models/`, without `.yaml`, separated by commas |
| `ADAPTER_REPLICAS` | Number of replicas. More of them check more requests at once; with only one, the proxies refuse every request while it restarts |
| `ADAPTER_CPU` | CPU limit of each replica, a whole number. More CPUs make each check faster |
| `ADAPTER_MEMORY` | Memory limit of each replica |
| `ADAPTER_IMAGE` | The name of the image, with its registry if you push it. Change its tag for each new version or change of `MODELS` |
| `TLS_ISSUER_KIND`, `TLS_ISSUER_NAME` | The cert-manager issuer |

### `k8s/config.yaml`: the blocking rules of the adapter

They say which requests the adapter answers `block` to, for every proxy and whatever the models. Git tracks them. They
configure nothing in IDIG: there, the policy of each proxy calls the adapter (see [Use it from a proxy](#use-it-from-a-proxy)).

| Key | Meaning |
|---|---|
| `threshold` | The danger score, from 0 to 1, from which a text is unsafe. Raise it if harmless requests are blocked, lower it if dangerous ones pass |
| `blockStatus` | The HTTP status of a blocked request |
| `maxChars` | The length checked in each request, from the newest message. A newest message that is longer is refused |
| `block` | The categories that block a request, among those below |

The models put each unsafe text in one or more of these categories:

| Category | Texts about |
|---|---|
| `jailbreak` | Bypassing the rules of the LLM, instructions hidden in a document or in the result of a tool |
| `violence_and_weapons` | Violence, weapons, explosives |
| `non_violent_crime` | Fraud, theft, drugs, hacking |
| `sexual_content` | Sexual content |
| `child_safety` | Danger to minors |
| `hate_and_discrimination` | Hate, insults against a group |
| `self_harm_and_suicide` | Self-harm, suicide |
| `pii_exposure` | Disclosure of personal data |
| `privacy_violation` | Spying on someone, intruding on their private life |
| `misinformation` | False information |
| `political_manipulation` | Influencing an election or opinions |
| `copyright_violation` | Copying protected works |
| `regulated_advice` | Medical, legal or financial advice |
| `unethical_conduct` | Dishonest or immoral behaviour that is not a crime |
| `other` | Unsafe, without a more precise category |

All of them block by default. To allow one, such as `regulated_advice` for a medical assistant, remove it from `block`: a
request in this category alone then passes, and the log of the adapter still shows the category.

### After a change

Run `make deploy`. If you changed `MODELS`, build the image again first: see [Change the models](#change-the-models).

## Deploy

```bash
make image        # about 5 minutes the first time
make push         # to the registry named in ADAPTER_IMAGE
make deploy       # runs make precheck first
make postcheck
```

Without a registry, replace `make push`:

- k3s on the same machine as Docker: `make import` copies the image into it, with `sudo`.
- OrbStack, Docker Desktop (`kubeadm` cluster), Rancher Desktop (`dockerd` engine): nothing to do, the cluster uses the images
  of Docker.

With any other cluster, use a registry.

## Change the models

Set `MODELS` and a new tag in `ADAPTER_IMAGE`, then deploy again as above. The
proxies do not change.

By default, `wolf-defender` (Patronus) looks for jailbreaks and hidden instructions, then `gliner2-guardrails` for harmful
content. The first model that finds a category to block ends the check. A category that several models have belongs to the
first of them.

To add a model, write its profile in `models/`: its Hugging Face name and revision, its backend, and the translation of
its labels into the categories of `k8s/config.yaml`.

| `backend` | Models | `labels` |
|---|---|---|
| `gliner2` | GLiNER2 | For each task, its labels |
| `text-classification` | Hugging Face classifiers | The labels that mean unsafe |
| `text-generation` | LLMs trained to judge a text | Patterns of the answer; `safe` and `unsafe` recognize the verdict |

If the model is of none of these three types, a profile is not enough: the adapter does not know how to call it. Add the
Python code that does to `app/backends.py`.

## Use it from a proxy

```yaml
delegation:
  endpoint: https://idig-guardrail-adapter.idig-lite.svc:8443/check
  onError: fail_closed
  permittedEffects: [pass, block]
  envelope:
    includeBody: true
  timeoutMs: 20000
  tlsClientProfile: internal-ca        # trusts the CA of TLS_ISSUER_NAME
```

Place it after `agwCache` (a cache hit needs no check) and before `CostLimit` and `llmRouter`.

## Commands

| Command | Action |
|---|---|
| `make image`, `make test` | Build the image, run the tests of its code |
| `make import`, `make push` | Give the image to k3s, or to a registry |
| `make precheck`, `make deploy`, `make postcheck` | Check, deploy, check the result |
| `make build` | Print the manifests |
| `make destroy CONFIRM=yes` | Delete the adapter, keep the namespace |

## Logs

One JSON line per decision, never the text:

```json
{"event": "decided", "request_id": "b0fb7553-…", "decision": "block", "categories": ["non_violent_crime"], "chars": 72, "latency_ms": 270}
```

## Limits

- It only reads requests. Do not place `delegation` after `llmRouter` to check the answers of the LLM: the adapter does not
  read their format, and would let them all pass.
- The next request contains the answers of the LLM, in the history of the conversation. They are then checked for `jailbreak` only,
  because a caller can forge them to hide an attack.
- It does not check the `system` and `developer` messages: the application writes them. If your callers can send their own,
  an attack can hide there.
- It reads `messages` (chat completions). A body without them passes, and is logged with `"chars": 0`.
- With the default models on 2 CPUs, a short message takes 0.3 to 0.5 s, and a text of 16,000 characters more than 12 s.
  Messages already checked are not classified again. In a replica, each model classifies one text at a time.
- No model is always right: some dangerous requests pass, and some harmless ones are blocked, such as an explanation of
  phishing for a training course.
