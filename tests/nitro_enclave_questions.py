"""Asked by nitro_enclave_sim.py from inside the started enclave image, with the app's environment."""

import json
import os
import socket
import ssl
import sys
from pathlib import Path

image, state, port = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
sys.path.insert(0, image)
trust = ssl.create_default_context(cafile=str(state / "input/fullchain.pem"))


def request(method, path, **headers):
    lines = [f"{method} {path} HTTP/1.1", "Host: api.example.com", "Connection: close"]
    lines += [f"{name.replace('_', '-')}: {value}" for name, value in headers.items()]
    with trust.wrap_socket(socket.create_connection(("127.0.0.1", port), 30), server_hostname="api.example.com") as peer:
        peer.sendall("\r\n".join([*lines, "", ""]).encode())
        answer, protocol = b"", peer.version()
        while chunk := peer.recv(65536):
            answer += chunk
    head, _, body = answer.decode().partition("\r\n\r\n")
    fields = dict(line.split(": ", 1) for line in head.split("\r\n")[1:])
    return {"status": int(head.split()[1]), "origin": fields.get("Access-Control-Allow-Origin"), "body": body,
            "tls": protocol}


answers = {"health": request("GET", "/health/presidio")}
for name, origin in (("site", "https://www.example.com"), ("stranger", "https://evil.example")):
    answers[name] = request("OPTIONS", "/prompt", Origin=origin, Access_Control_Request_Method="POST")

import app  # noqa: E402

answers["payment page"] = f"{app.get_public_web_app_url()}/account"
answers["redirect"] = {url: app.validate_redirect_url(url) for url in ("https://www.example.com/account", "https://evil.example/")}

import apple_iap  # noqa: E402

try:
    purchase, checks = apple_iap.normalize_from_signed_transaction_with_diagnostics(
        (state / "purchase.jws").read_text(), "pryv.pro", "Production")
    answers["purchase"] = {"status": purchase.status, "online": checks.online_checks_enabled}
except Exception as error:
    answers["purchase"] = repr(error)
answers["roots"] = apple_iap.APPLE_ROOT_CERT_DIR
answers["proxy"] = os.environ["HTTP_PROXY"]
print(json.dumps(answers))
