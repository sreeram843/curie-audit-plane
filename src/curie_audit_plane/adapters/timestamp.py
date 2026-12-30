"""Ask an outside RFC 3161 service to sign a fingerprint with the time, and check its receipts.

Uses the OpenSSL command, so anyone can repeat the check by hand with the same tool.
"""

from __future__ import annotations

import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import httpx

from curie_audit_plane.integrity.checkpoint import TimestampError

MAX_REPLY_BYTES = 65_536
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_TIME = re.compile(r"^Time stamp: (\w{3}\s+\d+ \d\d:\d\d:\d\d)(?:\.\d+)? (\d{4}) GMT$", re.MULTILINE)


def _openssl(*args: str | Path) -> str:
    try:
        done = subprocess.run(
            ["openssl", "ts", *map(str, args)], capture_output=True, text=True, errors="replace", timeout=30
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TimestampError("The openssl command did not run. OpenSSL 3 or newer is needed.") from exc
    if done.returncode:
        raise TimestampError("The timestamp is not valid for this fingerprint.")
    return done.stdout


class TimestampService:
    def __init__(self, url: str, ca_file: Path) -> None:
        self.url = url
        self.ca_file = Path(ca_file)

    def stamp(self, digest: str) -> bytes:
        """Send the 32-byte digest and a random number. Returns the receipt once it has been checked."""
        parsed = urlparse(self.url)
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS):
            raise TimestampError("The timestamp service must use https, unless it is on this computer.")
        with TemporaryDirectory(prefix="curie-timestamp-") as folder:
            query, reply = Path(folder) / "query.tsq", Path(folder) / "reply.tsr"
            _openssl("-query", "-digest", digest, "-sha256", "-cert", "-out", query)
            reply.write_bytes(self._post(query.read_bytes()))
            # Against the request, so the random number must match too: an old receipt cannot be played back.
            self._verify(reply, "-queryfile", query)
            return reply.read_bytes()

    def check(self, digest: str, receipt: bytes) -> datetime:
        """When the service signed this digest. Raises if the receipt is for something or someone else."""
        with TemporaryDirectory(prefix="curie-timestamp-") as folder:
            reply = Path(folder) / "reply.tsr"
            reply.write_bytes(receipt)
            return self._verify(reply, "-digest", digest)

    def _verify(self, reply: Path, *against: str | Path) -> datetime:
        if not self.ca_file.is_file():
            raise TimestampError(f"No timestamp service certificate at {self.ca_file}.")
        found = _TIME.search(_openssl("-reply", "-in", reply, "-text"))
        if found is None:
            raise TimestampError("The timestamp has no readable time.")
        at = datetime.strptime(" ".join(found.groups()), "%b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        # As of the time in the receipt, so it still checks after the service's certificate runs out.
        _openssl("-verify", *against, "-in", reply, "-CAfile", self.ca_file, "-attime", str(int(at.timestamp())))
        return at

    def _post(self, query: bytes) -> bytes:
        body = b""
        try:
            with httpx.stream(
                "POST", self.url, content=query, timeout=20,
                headers={"Content-Type": "application/timestamp-query", "User-Agent": "timestamp-client"},
            ) as response:
                if response.status_code != 200:
                    raise TimestampError(f"The timestamp service answered {response.status_code}.")
                for part in response.iter_bytes():
                    body += part
                    if len(body) > MAX_REPLY_BYTES:
                        raise TimestampError("The timestamp service sent too much.")
        except httpx.HTTPError as exc:
            raise TimestampError("The timestamp service could not be reached.") from exc
        return body
