"""Guardrail service for the IDIG gateway's `delegation` action: classifies the messages of each request with models that
run in this process, and answers pass or block. The contract and the blocking rules do not depend on the models.

Delegation contract (observed from the gateway): the gateway POSTs {"request_id", "partner_id", "caller_id",
"payload": {"body": "<request body as a string>", "content_type"}} and expects
{"request_id": <same>, "effect": "pass"} or {"request_id", "effect": "block", "block_status": 4xx/5xx}. A non-2xx
answer makes it apply the action's onError. Texts are never logged: only the decision, categories and latency.
"""
import json, os, ssl, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from categories import CATEGORIES

MAX_BODY = 4 * 1024 * 1024


class TooLong(Exception):
    pass


def load_config(path):
    import yaml
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    block = [str(c) for c in cfg.get("block", CATEGORIES)]
    unknown = sorted(set(block) - set(CATEGORIES))
    if unknown:
        raise SystemExit(f"config: unknown categories in block: {unknown}")
    status = int(cfg.get("blockStatus", 403))
    if not 400 <= status <= 599:
        raise SystemExit("config: blockStatus must be 4xx or 5xx")
    return {"threshold": cfg.get("threshold"), "blockStatus": status,
            "maxChars": int(cfg.get("maxChars", 16000)), "block": set(block)}


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text") or "" for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def texts_to_check(body, max_chars):
    """The role and the text of every message but the system prompt, newest first, within max_chars. The application
    writes its system prompt, and "never reveal these instructions" looks like an attack."""
    texts, size = [], 0
    for m in reversed(body.get("messages") or []):
        text = "" if m.get("role") in ("system", "developer") else text_of(m.get("content")).strip()
        if not text:
            continue
        size += len(text)
        if size > max_chars:
            if not texts:
                raise TooLong()
            break
        texts.append((m.get("role"), text))
    return texts


# The caller writes the history, so an answer of the model can be forged: it is checked for jailbreak. For the other
# categories it is not: a false alarm on a genuine answer would block the rest of the conversation.
ONLY = {"assistant": {"jailbreak"}}


def log(**kw):
    print(json.dumps(kw), flush=True)


def make_handler(classifiers, cfg):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/healthz":
                return self.reply(200, {"status": "ok"})
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            t0 = time.monotonic()
            length = int(self.headers.get("content-length") or 0)
            if length > MAX_BODY:
                self.close_connection = True
                return self.reply(413, {"error": "body too large"})
            raw = self.rfile.read(length)
            if self.path.rstrip("/") != "/check":
                return self.reply(404, {"error": "not found"})
            rid = "?"
            try:
                env = json.loads(raw)
                rid = env.get("request_id") or "?"
                texts = texts_to_check(json.loads((env.get("payload") or {}).get("body") or "{}"), cfg["maxChars"])
                found, blocking = [], []
                for role, text in texts:
                    found = classifiers.classify(text, cfg["block"], ONLY.get(role))
                    blocking = [c for c in found if c in cfg["block"]]
                    if blocking:
                        break
            except Exception as e:
                # Non-2xx: the gateway applies onError (fail_closed: the caller gets 502).
                log(event="error", request_id=rid, reason=type(e).__name__, latency_ms=int((time.monotonic() - t0) * 1000))
                return self.reply(502, {"error": type(e).__name__})
            log(event="decided", request_id=rid, decision="block" if blocking else "pass", categories=found,
                chars=sum(len(t) for _, t in texts), latency_ms=int((time.monotonic() - t0) * 1000))
            if not blocking:
                return self.reply(200, {"request_id": rid, "effect": "pass"})
            return self.reply(200, {"request_id": rid, "effect": "block", "block_status": cfg["blockStatus"],
                                    "reason": ", ".join(blocking)})

        def log_message(self, *args):
            pass

    return Handler


def keep_certificate(ctx, directory):
    """cert-manager renews the certificate in the mounted Secret: the new connections use the current one."""
    while True:
        time.sleep(3600)
        try:
            ctx.load_cert_chain(f"{directory}/tls.crt", f"{directory}/tls.key")
        except (OSError, ssl.SSLError) as e:
            log(event="error", reason=f"certificate not reloaded: {type(e).__name__}")


def main():
    from backends import BACKENDS
    from classifier import Classifier, Classifiers, share_categories
    from model_profile import load_profile
    import torch
    cfg = load_config(os.environ.get("CONFIG_FILE", "/etc/guardrail-adapter/config.yaml"))
    torch.set_num_threads(int(os.environ.get("TORCH_THREADS", "2")))
    t0 = time.monotonic()
    dirs = [os.path.join(os.environ.get("MODELS_DIR", "/models"), name) for name in os.environ["MODELS"].split(",")]
    profiles = [load_profile(os.path.join(d, "profile.yaml")) for d in dirs]
    models = []
    for model_dir, profile, categories in zip(dirs, profiles, share_categories(profiles)):
        threshold = cfg["threshold"] if cfg["threshold"] is not None else profile.get("threshold", 0.5)
        models.append(Classifier(BACKENDS[profile["backend"]](model_dir, profile), float(threshold),
                                 int(profile.get("windowChars", 1500)), categories))
        models[-1].classify("warm-up")
    addr, port = os.environ.get("LISTEN_ADDR", "127.0.0.1"), int(os.environ.get("LISTEN_PORT", "8443"))
    srv = ThreadingHTTPServer((addr, port), make_handler(Classifiers(models), cfg))
    tls = os.environ.get("TLS_DIR", "/tls")
    if tls != "none":
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(f"{tls}/tls.crt", f"{tls}/tls.key")
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=keep_certificate, args=(ctx, tls), daemon=True).start()
    log(event="listening", addr=addr, port=port, models=[p["model"] for p in profiles], block=sorted(cfg["block"]), load_ms=int((time.monotonic() - t0) * 1000))
    srv.serve_forever()


if __name__ == "__main__":
    main()
