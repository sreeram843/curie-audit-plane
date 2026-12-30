"""Fingerprint a folder of model files. Reads only.

Standard library only and Python 3.9 safe: it is also sent over SSH to the machine that holds the files.
The combined value can be checked by hand: shasum -a 256 of each file, sorted by path, then of that list.
"""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_WEIGHTS = (".safetensors", ".gguf", ".bin", ".npz")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint(folder):
    root = Path(folder).expanduser()
    names = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not any(part.startswith(".") for part in path.relative_to(root).parts)
    )
    if not any(name.endswith(_WEIGHTS) for name in names):
        raise ValueError(f"no weights file in {root}")
    hashes = {name: _sha256(root / name) for name in names}
    return {
        "files_sha256": hashlib.sha256("".join(f"{hashes[name]}  {name}\n" for name in names).encode()).hexdigest(),
        "weights": [{"name": name, "sha256": hashes[name]} for name in names if name.endswith(_WEIGHTS)],
        "file_count": len(names),
        "size_bytes": sum((root / name).stat().st_size for name in names),
        "measured_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 - Python 3.9 has no datetime.UTC
    }


if __name__ == "__main__":
    print(json.dumps(fingerprint(sys.argv[1])))
