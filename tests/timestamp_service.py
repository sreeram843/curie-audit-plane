"""A throwaway RFC 3161 timestamp service on 127.0.0.1, for tests and local trials. Never trust its stamps."""

import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_CONFIG = """
[req]
distinguished_name = dn
prompt = no
[dn]
CN = Test only, not a real timestamp service
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[signer]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, timeStamping
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[tsa]
default_tsa = main
[main]
serial = {root}/serial
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256
ess_cert_id_alg = sha256
"""


def _openssl(*args):
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True, timeout=30)


def make_authority(root: Path) -> Path:
    """Create a certificate authority and a signer under root. Returns the root certificate."""
    root.mkdir(parents=True, exist_ok=True)
    config = root / "tsa.cnf"
    config.write_text(_CONFIG.format(root=root))
    (root / "serial").write_text("01\n")
    new_key = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-config", config]
    _openssl("req", "-x509", *new_key, "-extensions", "ca", "-days", 30, "-keyout", root / "ca.key", "-out", root / "ca.pem")
    _openssl("req", *new_key, "-subj", "/CN=Test signer", "-keyout", root / "signer.key", "-out", root / "signer.csr")
    _openssl(
        "x509", "-req", "-in", root / "signer.csr", "-CA", root / "ca.pem", "-CAkey", root / "ca.key",
        "-CAcreateserial", "-extfile", config, "-extensions", "signer", "-days", 30, "-out", root / "signer.pem",
    )
    return root / "ca.pem"


def stamp(root: Path, request: bytes) -> bytes:
    (root / "request.tsq").write_bytes(request)
    _openssl(
        "ts", "-reply", "-config", root / "tsa.cnf", "-section", "main", "-queryfile", root / "request.tsq",
        "-signer", root / "signer.pem", "-inkey", root / "signer.key", "-out", root / "reply.tsr",
    )
    return (root / "reply.tsr").read_bytes()


@contextmanager
def running(root: Path, port: int = 0):
    """Yields (url, requests received, a dict whose "reply" can replace the honest answer)."""
    received, override = [], {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((dict(self.headers), body))
            status, reply = override["reply"](body) if "reply" in override else (200, stamp(root, body))
            self.send_response(status)
            self.send_header("Content-Type", "application/timestamp-reply")
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/", received, override
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve()
    certificate = folder / "ca.pem" if (folder / "ca.pem").exists() else make_authority(folder)
    with running(folder, int(sys.argv[2])) as (address, _, _):
        print(f"CAP_TIMESTAMP_URL={address} CAP_TIMESTAMP_CA_FILE={certificate}", flush=True)
        threading.Event().wait()
